"""Консольный режим — удобно для SteamOS/Linux, отладки и запуска из Steam."""

from __future__ import annotations

import argparse
import queue
import re
import sys
import time

from .ports import detect
from .tunnel import SidelaneEngine, human_bytes

STEAMID_RE = re.compile(r"^\d{17}$")


def _parse_pair(value: str | None) -> tuple[str, int] | None:
    if not value:
        return None
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit():
        raise SystemExit(f"Ожидался адрес вида host:port, получено: {value}")
    return host, int(port)


def _parse_steamid(value: str) -> int:
    value = value.strip()
    match = re.search(r"(\d{17})", value)
    if not match:
        raise SystemExit(f"Не похоже на SteamID64: {value!r}. Нужны 17 цифр, например 76561199032515685")
    return int(match.group(1))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sidelane",
        description="Sidelane — проброс локального порта друзьям через сеть Steam "
                    "(лобби, порты, чат).",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="открыть окно (по умолчанию)")
    sub.add_parser("scan", help="показать локальные порты и запущенные игры")

    host = sub.add_parser("host", help="раздавать локальный порт друзьям")
    host.add_argument("--port", type=int, required=True, help="порт локального сервера игры, напр. 25565")
    host.add_argument("--proto", choices=("tcp", "udp"), default="tcp")
    host.add_argument("--virtual-port", type=int, default=0, help="виртуальный порт Steam (обычно 0)")
    host.add_argument("--all", action="store_true", help="разрешить подключение не только друзьям")
    host.add_argument("--appid", type=int, default=480)

    join = sub.add_parser("join", help="подключиться к другу")
    join.add_argument("--friend", required=True, help="SteamID64 друга, который раздаёт порт")
    join.add_argument("--port", type=int, required=True, help="порт, который раздаёт друг (и порт для игры)")
    join.add_argument("--local-port", type=int, default=0,
                      help="свой локальный порт, если порт друга занят (по умолчанию подберётся сам)")
    join.add_argument("--proto", choices=("tcp", "udp"), default="tcp")
    join.add_argument("--virtual-port", type=int, default=0)
    join.add_argument("--bind", default="127.0.0.1", help="адрес локального слушателя")
    join.add_argument("--appid", type=int, default=480)

    for name, subparser in (("host", host), ("join", join)):
        # отладочный транспорт без Steam (для тестов на одной машине)
        subparser.add_argument("--transport", choices=("p2p", "ip"), default="p2p",
                               help=argparse.SUPPRESS)
        subparser.add_argument("--ip-target" if name == "join" else "--ip-listen",
                               default=None, help=argparse.SUPPRESS)
        subparser.add_argument("--ip-port", type=int, default=27100, help=argparse.SUPPRESS)
    return parser


def _short_status(status: dict) -> str:
    parts = []
    for share in status.get("shares", []):
        parts.append(f"раздаю {share['proto']}:{share['port']} "
                     f"conn={share['connections']} "
                     f"↑{human_bytes(share['up'])} ↓{human_bytes(share['down'])}")
    join = status.get("join")
    if join:
        route = (join.get("route") or {}).get("label") or "выбор маршрута"
        parts.append(f"подключён {join['proto']}:{join['port']} -> 127.0.0.1:{join['local_port']} "
                     f"[{route}] conn={join['connections']} "
                     f"↑{human_bytes(join['up'])} ↓{human_bytes(join['down'])}")
    return "  |  ".join(parts)


def _run_console(engine: SidelaneEngine) -> int:
    engine.start()
    started = False
    exit_code = 0
    last_status = ""
    try:
        while True:
            try:
                event = engine.events.get(timeout=1.0)
            except queue.Empty:
                continue
            kind = event[0]
            if kind == "log":
                stamp = time.strftime("%H:%M:%S")
                print(f"[{stamp}] {event[2]}", flush=True)
            elif kind == "ready":
                info = event[1]
                if info.get("reconnected"):
                    print(f"Steam: переподключён ({info['name']})", flush=True)
                else:
                    print(f"Steam: {info['name']} ({info['steamid']}), appid {info['appid']}", flush=True)
                engine.refresh_friends()
            elif kind == "steam_waiting":
                print("Steam недоступен — жду запуск клиента Steam…", flush=True)
            elif kind == "steam_lost":
                print("Соединение со Steam потеряно — переподключаюсь…", flush=True)
            elif kind == "invite":
                inv = event[1]
                who = inv.get("host_name") or str(inv.get("from") or "?")
                lock = " (под паролем)" if inv.get("locked") else ""
                print(f"Приглашение в лобби {inv.get('code')} от {who}{lock}", flush=True)
            elif kind == "invite_sent":
                inv = event[1]
                if inv.get("ok"):
                    print(f"Приглашение отправлено: {inv.get('steamid')}", flush=True)
                else:
                    print(f"Приглашение не доставлено: {inv.get('error') or 'нет ответа'}",
                          flush=True)
            elif kind == "lobby_error":
                print("Лобби: " + str(event[1]), flush=True)
            elif kind == "friends":
                names = ", ".join(f["name"] for f in event[1] if f["state"])[:220]
                if names:
                    print(f"Друзья в сети: {names}", flush=True)
            elif kind == "presence":
                seen = [f"{p['name']} ({len(p['shares'])} порт.)"
                        for p in event[1].values() if p.get("sidelane")]
                if seen:
                    print("Sidelane у друзей: " + ", ".join(seen), flush=True)
            elif kind == "status":
                status = event[1]
                if status.get("shares") or status.get("join"):
                    started = True
                text = _short_status(status)
                if text and text != last_status:
                    print("  " + text, flush=True)
                last_status = text
            elif kind == "fatal":
                print("ОШИБКА: " + event[1], file=sys.stderr, flush=True)
                return 1
            elif kind == "stopped":
                if started:
                    print(f"Остановлено: {event[1]}", flush=True)
                else:
                    print(f"Не запущено: {event[1]}", file=sys.stderr, flush=True)
                    exit_code = 1
                break
    except KeyboardInterrupt:
        print("\nВыход…", flush=True)
    finally:
        engine.shutdown()
        time.sleep(0.3)
    return exit_code


def _print_scan() -> int:
    rows = detect()
    if not rows:
        print("Ничего не слушает. Запустите сервер игры и повторите.")
        return 0
    print(f"{'Протокол':8} {'Порт':>6}  {'Игра':26} Процесс")
    for row in rows:
        game = row["game"] or "—"
        print(f"{row['proto'].upper():8} {row['port']:6}  {game[:26]:26} {row['process']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    shortcut_flags = {
        "--add-steam-shortcut": "--add",
        "--remove-steam-shortcut": "--remove",
        "--restart-add-steam": "--restart-add",
        "--restart-remove-steam": "--restart-remove",
    }
    if argv and argv[0] in shortcut_flags:
        from .steam_shortcut import main as shortcut_main

        rest = [shortcut_flags[argv[0]]] + argv[1:]
        return shortcut_main(rest)

    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.cmd or args.cmd == "gui":
        from .gui import main as gui_main

        return gui_main(appid=getattr(args, "appid", 480))
    if args.cmd == "scan":
        return _print_scan()

    transport = getattr(args, "transport", "p2p")
    engine = SidelaneEngine(appid=args.appid, transport=transport)

    if args.cmd == "host":
        if not 0 < args.port < 65536:
            raise SystemExit("Порт должен быть 1..65535")
        engine.start_host(proto=args.proto, port=args.port, virtual_port=args.virtual_port,
                          friends_only=not args.all,
                          ip_listen=_parse_pair(getattr(args, "ip_listen", None)))
    else:
        if not 0 < args.port < 65536:
            raise SystemExit("Порт должен быть 1..65535")
        friend = _parse_steamid(args.friend)
        engine.start_join(friend, proto=args.proto, port=args.port,
                          virtual_port=args.virtual_port, bind=args.bind,
                          local_port=args.local_port,
                          ip_target=_parse_pair(getattr(args, "ip_target", None)))
    return _run_console(engine)
