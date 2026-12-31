"""Движок Sidelane: лобби, локальные TCP/UDP-порты  <->  P2P-соединения Steam.

Один поток владеет Steam API и всеми сокетами, всё неблокирующее.

Лобби:
    * создатель открывает P2P listen-сокет на LOBBY_VPORT и публикует код лобби;
    * участники подключаются к создателю по SteamID (код лобби = base36 от accountid)
      и обмениваются JSON-сообщениями: состав лобби, чат, список раздач;
    * rich presence = ``3|<код>|<host_id>|<h|m>|<имя хоста>|<пароль 0/1>|<раздачи>``,
      поэтому друзья видят лобби в списке «Войти по другу» (сам пароль в presence не попадает);
    * у лобби может быть пароль: хост задаёт его при создании, гость присылает в ``hello``.

Раздача портов (создатель, можно несколько сразу):
    на каждый порт создаётся свой P2P listen-сокет (виртуальный порт),
    на каждое входящее соединение открывается локальный сокет к серверу игры.

Приём (участник, один друг за раз):
    слушаем 127.0.0.1:<свободный порт>, на каждого локального клиента
    открываем P2P-соединение с хостом.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import queue
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass, field

from . import nat
from .ports import find_free_port, game_name
from .steamnet import (
    CONN_CONNECTED,
    CONN_INVALID,
    SEND_RELIABLE,
    SEND_RELIABLE_NO_NAGLE,
    SEND_UNRELIABLE_NO_DELAY,
    SteamError,
    SteamNet,
    TERMINAL_STATES,
    describe_end,
)

CHUNK = 32 * 1024
MAX_BUFFER = 4 * 1024 * 1024
# Не копим больше ~128 КБ в очереди Steam на одно соединение: при 1 МБ/с это
# ~0.13 с задержки для мелких игровых пакетов вместо ~2 с при старых 512 КБ.
PENDING_CAP = 128 * 1024
DIRECT_PORT_BASE = 27100
DIRECT_PORT_TRIES = 20
PROBE_TIMEOUT = 3.0
PROBE_GRACE = 0.35
UDP_IDLE_TIMEOUT = 180.0
UDP_MAX_DGRAMS = 128
PRESENCE_EVERY = 18.0
PRESENCE_READ_EVERY = 12.0
FRIENDS_EVERY = 20.0
RELAY_WAIT_LIMIT = 10.0

LOBBY_VPORT = 10000
INVITE_VPORT = 10001
SHARE_VPORT_BASE = 10100
LOBBY_MAX = 8
PRESENCE_LIMIT = 240
STEAMID_BASE = 76561197960265728
_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@dataclass
class Share:
    key: str
    proto: str
    port: int
    virtual_port: int
    listen_handle: int
    friends_only: bool = True
    up: int = 0
    down: int = 0

    @property
    def title(self) -> str:
        return game_name(self.proto, self.port) or f"{self.proto.upper()}-порт {self.port}"


@dataclass
class Join:
    proto: str
    port: int
    local_port: int
    friend: int
    virtual_port: int
    listener: socket.socket
    ip_target: tuple | None = None
    direct: dict | None = None
    route: dict | None = None
    up: int = 0
    down: int = 0


@dataclass
class Link:
    conn: int
    sock: socket.socket
    proto: str
    peer: int = 0
    addr: tuple | None = None
    owns_sock: bool = True
    ready: bool = False
    closed: bool = False
    local_eof: bool = False
    check_friend: bool = False
    share_key: str | None = None
    join: bool = False
    to_local: bytearray = field(default_factory=bytearray)
    to_steam: bytearray = field(default_factory=bytearray)
    dgrams: list[bytes] = field(default_factory=list)
    up: int = 0
    down: int = 0
    last_active: float = field(default_factory=time.monotonic)
    preface: bytes = b""
    direct: bool = False
    route_label: str = ""


# ------------------------------------------------------------------ утилиты
def _clean_text(text: object, limit: int = 64) -> str:
    value = str(text or "")
    value = "".join(ch for ch in value if ch not in "|;:\r\n\t")
    return value.strip()[:limit]


def _clean_chat(text: object, limit: int = 500) -> str:
    value = str(text or "").replace("\r", "")
    value = "".join(ch for ch in value if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return value.strip()[:limit]


def lobby_code_for(steamid: int) -> str:
    account = int(steamid) - STEAMID_BASE
    if not 0 < account <= 0xFFFFFFFF:
        return ""
    out = []
    while account:
        account, rem = divmod(account, 36)
        out.append(_B36[rem])
    return "".join(reversed(out))


def steamid_from_code(code: str) -> int:
    text = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    if not text or any(ch not in _B36 for ch in text):
        return 0
    value = 0
    for ch in text:
        value = value * 36 + _B36.index(ch)
    if not 0 < value <= 0xFFFFFFFF:
        return 0
    return STEAMID_BASE + value


def _parse_shares(raw: str) -> list[dict]:
    shares: list[dict] = []
    for chunk in (raw or "").split(";"):
        bits = chunk.split(":")
        if len(bits) < 2 or bits[0] not in ("tcp", "udp"):
            continue
        try:
            port = int(bits[1])
            vport = int(bits[3]) if len(bits) > 3 and bits[3] else 0
        except ValueError:
            continue
        if not 0 < port < 65536:
            continue
        title = bits[2] if len(bits) > 2 and bits[2] else ""
        shares.append({
            "proto": bits[0],
            "port": port,
            "name": title or game_name(bits[0], port) or f"{bits[0].upper()} {port}",
            "virtual_port": vport,
        })
    return shares


def parse_presence(raw: str) -> dict | None:
    """Разобрать строку presence. None — это не наш клиент."""
    if not raw:
        return None
    if raw.startswith("1|"):
        parts = raw.split("|", 2)
        name = parts[1] if len(parts) > 1 else ""
        return {"name": name, "shares": _parse_shares(parts[2] if len(parts) > 2 else ""),
                "lobby": None}
    if raw.startswith("3|"):
        parts = raw.split("|", 6)
        if len(parts) < 7:
            return None
        _ver, code, host_raw, role, host_name, locked_raw, shares_raw = parts
        locked = locked_raw == "1"
    elif raw.startswith("2|"):
        parts = raw.split("|", 5)
        if len(parts) < 6:
            return None
        _ver, code, host_raw, role, host_name, shares_raw = parts
        locked = False
    else:
        return None
    if not code:
        return None
    try:
        host_id = int(host_raw)
    except ValueError:
        return None
    return {
        "name": host_name,
        "shares": _parse_shares(shares_raw),
        "lobby": {
            "code": code,
            "host_id": host_id,
            "host_name": host_name,
            "role": role or "m",
            "locked": locked,
        },
    }


def _valid_endpoint(ip: str, port: int) -> bool:
    try:
        addr = ipaddress.ip_address(str(ip))
    except ValueError:
        return False
    return bool(addr.version == 4 and 0 < int(port) < 65536
                and not addr.is_loopback and not addr.is_unspecified
                and not addr.is_multicast)


def _format_endpoints(endpoints: list[dict]) -> str:
    parts = []
    for ep in endpoints[:4]:
        ip = str(ep.get("ip") or "")
        try:
            port = int(ep.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if not _valid_endpoint(ip, port):
            continue
        prefix = "W" if ep.get("kind") == "wan" else "L"
        parts.append(f"{prefix}@{ip}:{port}")
    return ",".join(parts)


def _parse_endpoints(raw: str) -> list[dict]:
    out: list[dict] = []
    for chunk in str(raw or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        kind = "lan"
        if len(chunk) > 2 and chunk[1] == "@":
            kind = "wan" if chunk[0].upper() == "W" else "lan"
            chunk = chunk[2:]
        ip, sep, port_s = chunk.rpartition(":")
        if not sep or not port_s.isdigit():
            continue
        port = int(port_s)
        if not _valid_endpoint(ip, port):
            continue
        out.append({"kind": kind, "ip": ip, "port": port})
        if len(out) >= 8:
            break
    return out


def parse_direct_presence(raw: str) -> dict | None:
    """Разобрать отдельный ключ presence с адресами для прямого подключения."""
    if not raw or not raw.startswith("1|"):
        return None
    parts = raw.split("|", 2)
    if len(parts) < 3:
        return None
    token = parts[1].strip()
    endpoints = _parse_endpoints(parts[2])
    if not token or not endpoints:
        return None
    return {"token": token, "endpoints": endpoints}


def _normalize_direct(info: object) -> dict | None:
    """Привести direct-данные из лобби/presence к безопасному виду."""
    if not isinstance(info, dict):
        return None
    token = str(info.get("token") or "").strip()
    endpoints = info.get("endpoints")
    if not token or not isinstance(endpoints, list):
        return None
    clean: list[dict] = []
    for ep in endpoints:
        if not isinstance(ep, dict):
            continue
        ip = str(ep.get("ip") or "")
        try:
            port = int(ep.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if not _valid_endpoint(ip, port):
            continue
        kind = "wan" if ep.get("kind") == "wan" else "lan"
        item = {"kind": kind, "ip": ip, "port": port}
        if item not in clean:
            clean.append(item)
        if len(clean) >= 8:
            break
    if not clean:
        return None
    return {"token": token, "endpoints": clean}


def _password_digest(value: str) -> bytes:
    return hashlib.sha256(str(value or "").encode("utf-8")).digest()


def _steam_client_logged_in() -> bool:
    """Готов ли клиент Steam принять SteamAPI_Init (пользователь вошёл в аккаунт)."""
    if sys.platform != "win32":
        return True
    try:
        import winreg
    except ImportError:
        return True
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Valve\Steam\ActiveProcess") as key:
            value, _kind = winreg.QueryValueEx(key, "ActiveUser")
            return int(value) != 0
    except FileNotFoundError:
        return True
    except OSError:
        return True
    except (TypeError, ValueError):
        return False


class SidelaneEngine(threading.Thread):
    """Поток-движок. Общается с UI через очереди cmds / events."""

    def __init__(self, appid: int = 480, transport: str = "p2p") -> None:
        super().__init__(daemon=True, name="sidelane-engine")
        self.appid = appid
        self.transport = transport
        self.cmds: queue.Queue = queue.Queue()
        self.events: queue.Queue = queue.Queue()

        self.net: SteamNet | None = None
        self.shares: dict[str, Share] = {}
        self.share_by_handle: dict[int, str] = {}
        self.join: Join | None = None
        self.pending_join: dict | None = None
        self.links: dict[int, Link] = {}
        self.by_addr: dict[tuple, Link] = {}

        # лобби
        self.lobby: dict | None = None
        self.lobby_listen_handle: int | None = None
        self.lobby_conns: dict[int, dict] = {}
        self._pending_lobby_join: dict | None = None
        self._member_join_info: dict | None = None
        self._banned: set[int] = set()
        self._chat_seq = 0
        self._lobby_stats_at = 0.0
        self._lobby_ping_at = 0.0
        self.peer_up: dict[int, int] = {}
        self.peer_down: dict[int, int] = {}

        # приглашения в лобби
        self.invite_listen_handle: int | None = None
        self._invite_conns: dict[int, dict] = {}

        # прямой транспорт (SNS по IP, без relay Steam)
        self.direct_listen_handle: int | None = None
        self._direct_port = 0
        self._direct_token = secrets.token_urlsafe(12)
        self._direct_endpoints: list[dict] = []
        self._direct_mapped_port = 0
        self._nat_queue: queue.Queue = queue.Queue()
        self.direct_conns: dict[int, dict] = {}
        self.route_probes: dict[int, dict] = {}
        self._join_probe: dict | None = None

        self._restore_snapshot: dict | None = None
        self._had_ready = False
        self._last_alive_check = 0.0

        self._stop = threading.Event()
        self._last_status = 0.0
        self._last_friends = 0.0
        self._friends_pending = False
        self._friends: list[dict] = []
        self._last_presence = 0.0
        self._presence_value = ""
        self._direct_presence_value = ""
        self._last_presence_read = 0.0
        self._presence_busy = False
        self._presence: dict[int, dict] = {}
        self._presence_sent: dict | None = None
        self._avatars: dict[int, tuple[int, int, bytes]] = {}
        self._relay_warned = False
        self._vport_seq = 0

        self.total_up = 0
        self.total_down = 0
        self.join_up = 0
        self.join_down = 0

    # ------------------------------------------------------------- публичный API
    def cmd(self, name: str, **kwargs) -> None:
        self.cmds.put((name, kwargs))

    def log(self, level: str, text: str) -> None:
        self.events.put(("log", level, text))

    # совместимость с консольным режимом
    def start_host(self, proto: str, port: int, virtual_port: int = 0,
                   friends_only: bool = True, ip_listen: tuple | None = None) -> None:
        self.add_share(proto, port, friends_only=friends_only, ip_listen=ip_listen)

    def start_join(self, friend_steamid: int, proto: str, port: int, virtual_port: int = 0,
                   ip_target: tuple | None = None, bind: str = "127.0.0.1",
                   local_port: int = 0, direct: dict | None = None) -> None:
        self.cmd("join", friend=friend_steamid, proto=proto, port=port,
                 virtual_port=virtual_port, ip_target=ip_target, bind=bind,
                 local_port=local_port, direct=direct)

    def add_share(self, proto: str, port: int, friends_only: bool = True,
                  ip_listen: tuple | None = None, announce: bool = True) -> None:
        self.cmd("share", proto=proto, port=port, friends_only=friends_only,
                 ip_listen=ip_listen, announce=announce)

    def remove_share(self, key: str) -> None:
        self.cmd("unshare", key=key)

    def stop_join(self) -> None:
        self.cmd("stop_join")

    def stop_tunnel(self) -> None:
        self.cmd("stop_all")

    def refresh_friends(self) -> None:
        self.cmd("friends")

    def refresh_presence(self) -> None:
        self.cmd("presence")

    def create_lobby(self, password: str = "") -> None:
        self.cmd("lobby_create", password=str(password or ""))

    def leave_lobby(self) -> None:
        self.cmd("lobby_leave")

    def join_lobby(self, host_id: int, code: str = "", host_name: str = "",
                   password: str = "") -> None:
        self.cmd("lobby_join", host_id=int(host_id or 0), code=str(code or ""),
                 host_name=str(host_name or ""), password=str(password or ""))

    def join_lobby_by_code(self, code: str, password: str = "") -> None:
        self.cmd("lobby_join_code", code=str(code or ""), password=str(password or ""))

    def lobby_chat(self, text: str) -> None:
        self.cmd("lobby_chat", text=str(text or ""))

    def lobby_kick(self, steamid: int, ban: bool = False) -> None:
        self.cmd("lobby_kick", steamid=int(steamid or 0), ban=bool(ban))

    def invite_friend(self, steamid: int) -> None:
        self.cmd("lobby_invite", steamid=int(steamid or 0))

    def shutdown(self) -> None:
        self.cmd("shutdown")

    # ------------------------------------------------------------------ поток
    def run(self) -> None:
        while not self._stop.is_set():
            if not self._connect_steam_session():
                break
            if self._stop.is_set():
                break
            info = {
                "steamid": self.net.my_steamid,
                "name": self.net.my_name,
                "appid": self.appid,
                "relay": self.net.relay_status(),
                "code": lobby_code_for(self.net.my_steamid),
                "reconnected": self._had_ready,
            }
            self._had_ready = True
            self.events.put(("ready", info))
            self._restore_after_reconnect()

            lost_reason: str | None = None
            try:
                while not self._stop.is_set():
                    now = time.monotonic()
                    if now - self._last_alive_check >= 0.25:
                        self._last_alive_check = now
                        if not self._steam_alive():
                            lost_reason = "Соединение со Steam потеряно"
                            break
                    self.net.poll()
                    self._drain_commands()
                    if self._stop.is_set():
                        break
                    now = time.monotonic()
                    self._activate_pending_join()
                    self._activate_pending_lobby()
                    self._step()
                    self._maybe_refresh_friends()
                    self._maybe_publish_presence()
                    self._read_friend_presence()
                    self._publish_status()
                    time.sleep(0.004)
            except Exception as exc:  # noqa: BLE001
                lost_reason = f"Движок упал: {exc}"
                self.events.put(("log", "error", lost_reason))

            if self._stop.is_set():
                break

            # Steam перезапустился / соединение потеряно — сохраняем состояние и переподключаемся
            reason = lost_reason or "Steam недоступен"
            self.events.put(("steam_lost", reason))
            self.log("warn", "Steam перезапущен или недоступен — переподключаюсь…")
            self._capture_reconnect_snapshot()
            try:
                self._teardown_all()
            except Exception as exc:  # noqa: BLE001
                self.events.put(("log", "error", f"Ошибка очистки: {exc}"))
            self._shutdown_net()

        self._teardown_all()
        self._shutdown_net()

    def _connect_steam_session(self) -> bool:
        """Инициализация Steam с ожиданием, пока клиент Steam не будет запущен."""
        waiting_announced = False
        while not self._stop.is_set():
            if not _steam_client_logged_in():
                if not waiting_announced:
                    waiting_announced = True
                    self.events.put(("steam_waiting", "Ожидание клиента Steam…"))
                    self.log("warn", "Steam недоступен — жду и пробую снова…")
                self._sleep_draining(1.0)
                continue
            net = SteamNet(appid=self.appid)
            try:
                net.init(fresh_copy=self._had_ready)
                if self._had_ready and not self._wait_steam_stable(net, 2.0):
                    try:
                        net.shutdown()
                    except Exception:
                        pass
                    if self._stop.is_set():
                        return False
                    if not waiting_announced:
                        waiting_announced = True
                        self.events.put(("steam_waiting", "Ожидание клиента Steam…"))
                        self.log("warn", "Steam ещё не готов — жду и пробую снова…")
                    self._sleep_draining(1.0)
                    continue
            except Exception as exc:  # noqa: BLE001
                try:
                    net.shutdown()
                except Exception:
                    pass
                if isinstance(exc, SteamError) and "Не найден steam_api64.dll" in str(exc):
                    self.events.put(("fatal", str(exc)))
                    return False
                message = (str(exc) if isinstance(exc, SteamError)
                           else f"Не удалось инициализировать Steam: {exc}")
                if not waiting_announced:
                    waiting_announced = True
                    self.events.put(("steam_waiting", message))
                    self.log("warn", "Steam недоступен — жду и пробую снова…")
                self._sleep_draining(2.0)
                continue
            self.net = net
            self.invite_listen_handle = None
            self._ensure_invite_listener()
            return True
        return False

    def _wait_steam_stable(self, net: SteamNet, seconds: float) -> bool:
        """Переподключение засчитываем, только если Steam стабилен пару секунд."""
        deadline = time.monotonic() + seconds
        while not self._stop.is_set() and time.monotonic() < deadline:
            try:
                if not net.is_steam_running():
                    return False
                net.poll()
            except Exception:
                return False
            self._drain_commands_disconnected()
            time.sleep(0.1)
        return not self._stop.is_set()

    def _sleep_draining(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self._stop.is_set() and time.monotonic() < deadline:
            self._drain_commands_disconnected()
            time.sleep(0.05)

    def _drain_commands_disconnected(self) -> None:
        while True:
            try:
                name, kwargs = self.cmds.get_nowait()
            except queue.Empty:
                return
            if name == "shutdown":
                self._stop.set()
            elif name in ("lobby_create", "lobby_join", "lobby_join_code"):
                self._lobby_error("Steam ещё не подключён — подождите…")
            elif name in ("share", "join"):
                self.log("warn", "Steam ещё не подключён — подождите…")

    def _steam_alive(self) -> bool:
        if self.net is None:
            return False
        check = getattr(self.net, "is_steam_running", None)
        if check is None:
            return True
        try:
            return bool(check())
        except Exception:
            return False

    def _shutdown_net(self) -> None:
        net = self.net
        self.net = None
        self.lobby_listen_handle = None
        self.invite_listen_handle = None
        if net is None:
            return
        try:
            if getattr(net, "connected", False):
                net.clear_presence()
        except Exception:
            pass
        try:
            net.shutdown()
        except Exception:
            pass

    def _capture_reconnect_snapshot(self) -> None:
        snap: dict = {
            "shares": [],
            "host_lobby": None,
            "lobby_member": None,
            "pending_lobby_join": None,
            "join": None,
        }
        for share in self.shares.values():
            snap["shares"].append({
                "proto": share.proto,
                "port": share.port,
                "friends_only": share.friends_only,
            })
        lobby = self.lobby
        if lobby is not None:
            if lobby.get("is_host"):
                snap["host_lobby"] = {
                    "password_hash": lobby.get("password_hash") or b"",
                    "messages": [dict(m) for m in lobby.get("messages", [])],
                    "host_name": lobby.get("host_name") or "",
                }
            else:
                info = self._member_join_info or {}
                snap["lobby_member"] = {
                    "host_id": int(lobby.get("host_id") or info.get("host_id") or 0),
                    "code": str(lobby.get("code") or info.get("code") or ""),
                    "host_name": str(lobby.get("host_name") or info.get("host_name") or ""),
                    "password": str(info.get("password") or ""),
                }
        elif self._pending_lobby_join is not None:
            snap["pending_lobby_join"] = dict(self._pending_lobby_join)
        if self.pending_join is not None:
            snap["join"] = dict(self.pending_join)
        elif self.join is not None:
            j = self.join
            snap["join"] = {
                "proto": j.proto,
                "port": j.port,
                "friend": j.friend,
                "virtual_port": j.virtual_port,
                "ip_target": j.ip_target,
                "bind": "127.0.0.1",
                "local_port": j.local_port,
                "direct": j.direct,
            }
        self._restore_snapshot = snap

    def _restore_after_reconnect(self) -> None:
        snap = self._restore_snapshot
        self._restore_snapshot = None
        self._last_alive_check = time.monotonic()
        self._last_friends = 0.0
        self._last_presence = 0.0
        self._last_presence_read = 0.0
        self._friends_pending = True
        self._presence_value = ""
        self._presence_sent = None
        if not snap:
            return
        host_lobby = snap.get("host_lobby")
        if host_lobby is not None:
            self._restore_host_lobby(host_lobby)
        for item in snap.get("shares") or []:
            try:
                self._start_share(dict(item))
            except Exception as exc:  # noqa: BLE001
                self.log("error", f"Не удалось восстановить раздачу: {exc}")
        if host_lobby is None:
            member = snap.get("lobby_member")
            pending = snap.get("pending_lobby_join")
            if member is not None:
                self._start_join_lobby(dict(member))
            elif pending is not None:
                self._pending_lobby_join = dict(pending)
                self._activate_pending_lobby()
        join_cfg = snap.get("join")
        if join_cfg is not None:
            try:
                self._start_join(dict(join_cfg))
            except Exception as exc:  # noqa: BLE001
                self.log("error", f"Не удалось восстановить подключение: {exc}")

    def _restore_host_lobby(self, info: dict) -> None:
        if self.lobby is not None or self.transport != "p2p" or self.net is None:
            return
        code = lobby_code_for(self.net.my_steamid)
        if not code:
            return
        try:
            handle = self.net.listen_p2p(LOBBY_VPORT)
        except SteamError as exc:
            self._lobby_error(f"Не удалось восстановить лобби: {exc}")
            return
        self.lobby_listen_handle = handle
        self._banned.clear()
        self._chat_seq = 0
        messages = [dict(m) for m in (info.get("messages") or [])]
        for m in messages:
            try:
                self._chat_seq = max(self._chat_seq, int(m.get("id") or 0))
            except (TypeError, ValueError):
                pass
        self.lobby = {
            "code": code,
            "host_id": self.net.my_steamid,
            "host_name": self.net.my_name,
            "is_host": True,
            "password_hash": info.get("password_hash") or b"",
            "members": [{"id": self.net.my_steamid, "name": self.net.my_name, "host": True}],
            "shares": [],
            "messages": messages,
        }
        self.log("ok", "Лобби восстановлено после перезапуска Steam")
        restored_note = "Steam перезапущен — лобби восстановлено"
        if not messages or messages[-1].get("text") != restored_note:
            self._add_system_message(restored_note)
        self._sync_lobby(broadcast=False)
        self._publish_status(force=True)

    def _drain_commands(self) -> None:
        while True:
            try:
                name, kwargs = self.cmds.get_nowait()
            except queue.Empty:
                return
            try:
                if name == "share":
                    self._start_share(kwargs)
                elif name == "unshare":
                    self._stop_share(str(kwargs.get("key", "")))
                elif name == "join":
                    self._start_join(kwargs)
                elif name == "stop_join":
                    self._stop_join()
                elif name == "stop_all":
                    self._teardown_all()
                    self.events.put(("stopped", "остановлено вручную"))
                elif name == "friends":
                    self._friends_pending = True
                elif name == "presence":
                    self._last_presence_read = 0.0
                    self._last_presence = 0.0
                elif name == "lobby_create":
                    self._create_lobby(str(kwargs.get("password") or ""))
                elif name == "lobby_leave":
                    self._leave_lobby()
                elif name == "lobby_join":
                    self._start_join_lobby(kwargs)
                elif name == "lobby_join_code":
                    self._start_join_lobby_code(kwargs)
                elif name == "lobby_chat":
                    self._lobby_chat(str(kwargs.get("text", "")))
                elif name == "lobby_kick":
                    self._lobby_kick(int(kwargs.get("steamid") or 0),
                                     bool(kwargs.get("ban")))
                elif name == "lobby_invite":
                    self._lobby_invite(int(kwargs.get("steamid") or 0))
                elif name == "shutdown":
                    self._stop.set()
                    self.events.put(("stopped", "выход"))
            except SteamError as exc:
                self.events.put(("log", "error", str(exc)))
                key = str(kwargs.get("key", ""))
                if key:
                    self._stop_share(key, quiet=True)
                self.events.put(("stopped", str(exc)))

    # ------------------------------------------------------------------ лобби
    def _public_lobby(self) -> dict | None:
        if not self.lobby:
            return None
        return {
            "code": self.lobby["code"],
            "host_id": self.lobby["host_id"],
            "host_name": self.lobby["host_name"],
            "is_host": bool(self.lobby.get("is_host")),
            "locked": bool(self.lobby.get("password_hash") or self.lobby.get("locked")),
            "members": [dict(m) for m in self.lobby.get("members", [])],
            "shares": [dict(s) for s in self.lobby.get("shares", [])],
            "messages": [dict(m) for m in self.lobby.get("messages", [])],
            "host_ping": int(self.lobby.get("host_ping") or 0),
            "direct": (self._direct_info() if self.lobby.get("is_host")
                       else (self.lobby.get("direct") or {})),
            "max": LOBBY_MAX,
        }

    def _emit_lobby(self) -> None:
        self.events.put(("lobby", self._public_lobby()))

    def _lobby_error(self, message: str, code: str = "") -> None:
        self.log("error", message)
        self.events.put(("lobby_error", message, code))

    def _create_lobby(self, password: str = "") -> None:
        if self.lobby is not None:
            return
        if self.transport != "p2p":
            self._lobby_error("Лобби доступно только через Steam.")
            return
        code = lobby_code_for(self.net.my_steamid)
        if not code:
            self._lobby_error("Не удалось получить код лобби.")
            return
        try:
            handle = self.net.listen_p2p(LOBBY_VPORT)
        except SteamError as exc:
            self._lobby_error(f"Не удалось открыть лобби: {exc}")
            return
        password = _clean_text(password, 64)
        self.lobby_listen_handle = handle
        self._banned.clear()
        self._chat_seq = 0
        self.lobby = {
            "code": code,
            "host_id": self.net.my_steamid,
            "host_name": self.net.my_name,
            "is_host": True,
            "password_hash": _password_digest(password) if password else b"",
            "members": [{"id": self.net.my_steamid, "name": self.net.my_name, "host": True}],
            "shares": [],
            "messages": [],
        }
        self.log("ok", "Лобби создано" + (" (под паролем)" if password else ""))
        self._add_system_message("Лобби создано" + (" — вход по паролю" if password else ""))
        self._sync_lobby(broadcast=False)
        self._publish_status(force=True)

    def _member_stats(self, sid: int) -> dict:
        """Сводка по участнику для панели Members (байты, соединения, пинг)."""
        active = [link for link in self.links.values() if not link.closed]
        if self.net is not None and sid == self.net.my_steamid:
            up = self.total_up + sum(link.up for link in active)
            down = self.total_down + sum(link.down for link in active)
            conns = len(active)
        else:
            mine = [link for link in active if link.peer == sid]
            up = self.peer_up.get(sid, 0) + sum(link.up for link in mine)
            down = self.peer_down.get(sid, 0) + sum(link.down for link in mine)
            conns = len(mine)
        ping = 0
        if self.lobby:
            for m in self.lobby.get("members", []):
                if int(m.get("id") or 0) == sid:
                    ping = int(m.get("ping") or 0)
                    break
        return {"up": up, "down": down, "conns": conns, "ping": ping}

    def _enrich_lobby_members(self) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            return
        for m in self.lobby.get("members", []):
            m.update(self._member_stats(int(m.get("id") or 0)))

    def _sync_lobby(self, broadcast: bool = True) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            self._emit_lobby()
            return
        self.lobby["shares"] = [
            {
                "key": share.key,
                "proto": share.proto,
                "port": share.port,
                "name": share.title,
                "virtual_port": share.virtual_port,
            }
            for share in self.shares.values()
        ]
        self._enrich_lobby_members()
        if broadcast:
            self._broadcast_lobby()
        self._emit_lobby()
        self._publish_presence(force=True)

    def _push_lobby_stats(self) -> None:
        """Разослать участникам свежие счётчики (без перепубликации presence)."""
        if not self.lobby or not self.lobby.get("is_host"):
            return
        self._enrich_lobby_members()
        if any(info.get("joined") for info in self.lobby_conns.values()):
            self._broadcast_lobby()
        self._emit_lobby()

    def _lobby_heartbeat(self, now: float) -> None:
        if not self.lobby:
            return
        if self.lobby.get("is_host"):
            if now - self._lobby_ping_at >= 2.0:
                self._lobby_ping_at = now
                stamp = int(time.time() * 1000)
                for conn, info in list(self.lobby_conns.items()):
                    if info.get("joined") and self.net.state(conn) == CONN_CONNECTED:
                        self._send_lobby(conn, {"type": "ping", "t": stamp})
            if now - self._lobby_stats_at >= 1.0:
                self._lobby_stats_at = now
                self._push_lobby_stats()
        else:
            if now - self._lobby_ping_at >= 2.0:
                self._lobby_ping_at = now
                stamp = int(time.time() * 1000)
                for conn, info in list(self.lobby_conns.items()):
                    if info.get("joined") and self.net.state(conn) == CONN_CONNECTED:
                        self._send_lobby(conn, {"type": "ping", "t": stamp})

    def _broadcast_lobby(self, exclude: int | None = None) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            return
        payload = {"type": "state", "lobby": self._public_lobby()}
        for conn, info in list(self.lobby_conns.items()):
            if conn == exclude or not info.get("joined"):
                continue
            self._send_lobby(conn, payload)

    def _send_lobby(self, conn: int, obj: dict) -> None:
        info = self.lobby_conns.get(conn)
        if info is None:
            return
        try:
            data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        except (TypeError, ValueError):
            return
        info["out"] += data
        self._flush_lobby(conn)

    def _flush_lobby(self, conn: int) -> None:
        info = self.lobby_conns.get(conn)
        if not info or not info["out"]:
            return
        if self.net.state(conn) != CONN_CONNECTED:
            return
        out = info["out"]
        while out:
            chunk = bytes(out[:8192])
            code = self.net.send(conn, chunk, SEND_RELIABLE_NO_NAGLE)
            if code == 25:
                break
            if code != 1:
                self._close_lobby_conn(conn, "не удалось отправить")
                return
            del out[:len(chunk)]

    def _close_lobby_conn(self, conn: int, reason: str = "", linger: bool = True) -> None:
        info = self.lobby_conns.pop(conn, None)
        if info is None:
            return
        try:
            self.net.close(conn, linger=linger)
        except Exception:
            pass

    def _lobby_close_soon(self, conn: int) -> None:
        """Закрыть соединение чуть позже: надёжная доставка последнего сообщения
        (kicked / lobby_closed / error) важнее, чем пара миллисекунд."""
        info = self.lobby_conns.get(conn)
        if info is None or info.get("close_at") is not None:
            return
        info["close_at"] = time.monotonic() + 0.75

    def _drain_lobby_inbox(self, conn: int, info: dict) -> None:
        try:
            messages = self.net.receive(conn)
        except Exception:
            messages = None
        if messages is None:
            return
        for raw in messages:
            info["buf"] += raw
            if len(info["buf"]) > 256 * 1024:
                self._close_lobby_conn(conn, "слишком много данных")
                return
            while True:
                pos = info["buf"].find(b"\n")
                if pos < 0:
                    break
                line = bytes(info["buf"][:pos])
                del info["buf"][:pos + 1]
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    self._handle_lobby_message(conn, obj)
                if conn not in self.lobby_conns:
                    return

    def _on_lobby_incoming(self, conn: int, peer: int) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            self.net.close(conn, linger=False)
            return
        self.lobby_conns[conn] = {
            "role": "host", "peer": int(peer), "name": "", "buf": bytearray(),
            "out": bytearray(), "joined": False, "created": time.monotonic(),
        }

    def _step_lobby(self) -> None:
        now = time.monotonic()
        for conn, info in list(self.lobby_conns.items()):
            if conn not in self.lobby_conns:
                continue
            state = self.net.state(conn)
            if state == CONN_INVALID or state in TERMINAL_STATES:
                # сначала дочитываем то, что успело прийти (kicked / lobby_closed / error)
                self._drain_lobby_inbox(conn, info)
                if conn in self.lobby_conns:
                    self._on_lobby_closed(conn, 0)
                continue
            if state != CONN_CONNECTED:
                if (info["role"] == "member" and not info.get("joined")
                        and now - info.get("created", now) > 15.0):
                    self._close_lobby_conn(conn, "timeout")
                    if self._pending_lobby_join is None and self.lobby is None:
                        self._lobby_error("Хост лобби не отвечает")
                continue
            self._flush_lobby(conn)
            if conn not in self.lobby_conns:
                continue
            self._drain_lobby_inbox(conn, info)
            if conn not in self.lobby_conns:
                continue
            close_at = info.get("close_at")
            if close_at is not None and now >= close_at:
                self._close_lobby_conn(conn, "")
        self._lobby_heartbeat(now)

    def _handle_lobby_message(self, conn: int, msg: dict) -> None:
        info = self.lobby_conns.get(conn)
        if info is None:
            return
        kind = str(msg.get("type", ""))
        if info["role"] == "host":
            self._handle_lobby_host_msg(conn, info, kind, msg)
        else:
            self._handle_lobby_member_msg(conn, info, kind, msg)

    def _handle_lobby_host_msg(self, conn: int, info: dict, kind: str, msg: dict) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            return
        if kind == "hello":
            if info.get("joined"):
                return
            peer = int(info.get("peer") or 0)
            sid = int(msg.get("steamid") or peer or 0)
            if peer and sid and peer != sid:
                self._send_lobby(conn, {"type": "error", "message": "Неверный SteamID"})
                self._lobby_close_soon(conn)
                return
            sid = sid or peer
            code = str(msg.get("code") or "").strip().upper()
            if code and code != self.lobby["code"]:
                self._send_lobby(conn, {"type": "error", "message": "Неверный код лобби"})
                self._lobby_close_soon(conn)
                return
            if sid in self._banned:
                self._send_lobby(conn, {"type": "error", "message": "Вы забанены в этом лобби"})
                self._lobby_close_soon(conn)
                return
            expected = self.lobby.get("password_hash") or b""
            if expected:
                given = str(msg.get("password") or "")
                if not given:
                    self._send_lobby(conn, {
                        "type": "error", "code": "password_required",
                        "message": "Это лобби закрыто паролем",
                    })
                    self._lobby_close_soon(conn)
                    return
                if not hmac.compare_digest(_password_digest(given), expected):
                    self._send_lobby(conn, {
                        "type": "error", "code": "password_wrong",
                        "message": "Неверный пароль лобби",
                    })
                    self._lobby_close_soon(conn)
                    return
            members = self.lobby["members"]
            if len(members) >= LOBBY_MAX and all(m["id"] != sid for m in members):
                self._send_lobby(conn, {"type": "error",
                                        "message": f"Лобби заполнено (максимум {LOBBY_MAX})"})
                self._lobby_close_soon(conn)
                return
            name = _clean_text(msg.get("name") or self.net.name_of(sid), 40)
            if not any(m["id"] == sid for m in members):
                members.append({"id": sid, "name": name, "host": False})
            info["joined"] = True
            info["name"] = name
            self.log("ok", f"{name} вошёл в лобби")
            self._add_system_message(f"{name} вошёл в лобби")
            self._sync_lobby()
        elif kind == "chat":
            if not info.get("joined"):
                return
            text = _clean_chat(msg.get("text"), 500)
            if text:
                self._add_chat_message(int(info.get("peer") or 0),
                                       info.get("name") or self.net.name_of(info.get("peer") or 0),
                                       text)
                self._sync_lobby()
        elif kind == "leave":
            self._on_lobby_closed(conn, 0)
        elif kind == "ping":
            self._send_lobby(conn, {"type": "pong", "t": msg.get("t")})
        elif kind == "pong":
            try:
                rtt = int(time.time() * 1000) - int(msg.get("t") or 0)
            except (TypeError, ValueError):
                return
            if 0 <= rtt < 60000:
                sid = int(info.get("peer") or 0)
                changed = False
                for m in self.lobby.get("members", []):
                    if int(m.get("id") or 0) == sid and int(m.get("ping") or 0) != rtt:
                        m["ping"] = rtt
                        changed = True
                        break
                if changed:
                    self._push_lobby_stats()

    def _handle_lobby_member_msg(self, conn: int, info: dict, kind: str, msg: dict) -> None:
        if kind == "state":
            lobby = msg.get("lobby")
            if not isinstance(lobby, dict):
                return
            new = {
                "code": str(lobby.get("code") or ""),
                "host_id": int(lobby.get("host_id") or 0),
                "host_name": str(lobby.get("host_name") or ""),
                "is_host": False,
                "locked": bool(lobby.get("locked")),
                "members": [dict(m) for m in lobby.get("members", []) if isinstance(m, dict)],
                "shares": [dict(s) for s in lobby.get("shares", []) if isinstance(s, dict)],
                "messages": [dict(m) for m in lobby.get("messages", []) if isinstance(m, dict)],
                "host_ping": int((self.lobby or {}).get("host_ping") or 0),
                "direct": _normalize_direct(lobby.get("direct")) or {},
            }
            first = not info.get("joined")
            self.lobby = new
            if first:
                info["joined"] = True
                self.log("ok", "Вы вошли в лобби")
                self._publish_presence(force=True)
            self._emit_lobby()
        elif kind == "error":
            message = str(msg.get("message") or "Хост отклонил вход")
            self._lobby_error(message, str(msg.get("code") or ""))
            self._close_lobby_conn(conn, "ошибка лобби")
            self._clear_lobby_local()
        elif kind == "kicked":
            banned = bool(msg.get("banned"))
            self._lobby_error("Вас исключили из лобби" + (" (бан)" if banned else ""))
            self._close_lobby_conn(conn, "исключён")
            self._clear_lobby_local()
        elif kind == "lobby_closed":
            self._lobby_error("Хост закрыл лобби")
            self._close_lobby_conn(conn, "лобби закрыто")
            self._clear_lobby_local()
        elif kind == "ping":
            self._send_lobby(conn, {"type": "pong", "t": msg.get("t")})
        elif kind == "pong":
            try:
                rtt = int(time.time() * 1000) - int(msg.get("t") or 0)
            except (TypeError, ValueError):
                return
            if self.lobby is not None and 0 <= rtt < 60000:
                self.lobby["host_ping"] = rtt
                self._emit_lobby()

    def _clear_lobby_local(self) -> None:
        self.lobby = None
        self._pending_lobby_join = None
        self._member_join_info = None
        self._stop_join(quiet=True)
        self._publish_presence(force=True)
        self._emit_lobby()
        self._publish_status(force=True)

    def _on_lobby_closed(self, conn: int, code: int) -> None:
        info = self.lobby_conns.pop(conn, None)
        if info is None:
            return
        # освобождаем запись соединения в SteamNet (даже если она уже в конечном статусе)
        try:
            self.net.close(conn, linger=False)
        except Exception:
            pass
        if info["role"] == "host":
            if self.lobby and self.lobby.get("is_host") and info.get("joined"):
                sid = int(info.get("peer") or 0)
                before = len(self.lobby["members"])
                self.lobby["members"] = [m for m in self.lobby["members"] if m["id"] != sid]
                if len(self.lobby["members"]) != before:
                    name = info.get("name") or self.net.name_of(sid)
                    self.log("info", f"{name} покинул лобби")
                    self._add_system_message(f"{name} покинул лобби")
                    self._sync_lobby()
        elif info["role"] == "member":
            if self.lobby is not None and not self.lobby.get("is_host"):
                self._lobby_error("Связь с лобби потеряна")
                self._clear_lobby_local()
            elif self._pending_lobby_join is not None:
                self._lobby_error("Не удалось подключиться к лобби")
                self._pending_lobby_join = None

    def _start_join_lobby(self, kwargs: dict) -> None:
        if self.lobby is not None:
            self._lobby_error("Вы уже в лобби")
            return
        if self.transport != "p2p":
            self._lobby_error("Лобби доступно только через Steam.")
            return
        host_id = int(kwargs.get("host_id") or 0)
        code = str(kwargs.get("code") or "").strip().upper()
        if not host_id and code:
            host_id = steamid_from_code(code)
        if not host_id:
            self._lobby_error("Неверный код лобби")
            return
        if host_id == self.net.my_steamid:
            self._lobby_error("Это ваш собственный код — нажмите «Создать лобби».")
            return
        self._pending_lobby_join = {
            "host_id": host_id,
            "code": code,
            "host_name": str(kwargs.get("host_name") or ""),
            "password": str(kwargs.get("password") or ""),
            "relay_warned": False,
            "created": time.monotonic(),
        }
        self._member_join_info = None
        self._activate_pending_lobby()

    def _start_join_lobby_code(self, kwargs: dict) -> None:
        code = str(kwargs.get("code") or "").strip().upper()
        host_id = steamid_from_code(code)
        if not host_id:
            self._lobby_error("Код лобби — 6–7 латинских букв и цифр, например ABC123.")
            return
        self._start_join_lobby({
            "host_id": host_id, "code": code,
            "password": str(kwargs.get("password") or ""),
        })

    def _relay_gate(self, cfg: dict) -> bool:
        """Можно ли уже пробовать P2P-подключение.

        Если relay в процессе инициализации (NeverTried/Waiting/Attempting/Retrying) —
        ждём, но не дольше RELAY_WAIT_LIMIT секунд. Если relay уже признан недоступным
        (Failed/CannotTry) — не блокируем навсегда: пробуем соединиться напрямую.
        """
        if self.transport != "p2p":
            return True
        status = self.net.relay_status()
        if status == 100:
            return True
        if status not in (1, 2, 3, -10):
            return True
        now = time.monotonic()
        started = cfg.get("wait_started")
        if started is None:
            cfg["wait_started"] = now
            return False
        return now - started >= RELAY_WAIT_LIMIT

    def _activate_pending_lobby(self) -> None:
        cfg = self._pending_lobby_join
        if cfg is None:
            return
        if not self._relay_gate(cfg):
            if not cfg["relay_warned"]:
                cfg["relay_warned"] = True
                self.log("info", "Ждём готовности сети Steam (relay), чтобы войти в лобби…")
            return
        try:
            conn = self.net.connect_p2p(cfg["host_id"], LOBBY_VPORT)
        except SteamError as exc:
            self._pending_lobby_join = None
            self._lobby_error(str(exc))
            return
        self._pending_lobby_join = None
        self._member_join_info = dict(cfg)
        self.lobby_conns[conn] = {
            "role": "member", "peer": cfg["host_id"], "name": self.net.my_name,
            "buf": bytearray(), "out": bytearray(), "joined": False,
            "created": time.monotonic(),
        }
        self._send_lobby(conn, {
            "type": "hello", "code": cfg["code"],
            "password": cfg.get("password") or "",
            "steamid": self.net.my_steamid, "name": self.net.my_name,
        })
        self.log("info", f"Подключаюсь к лобби {cfg['code'] or cfg['host_id']}…")

    def _leave_lobby(self, quiet: bool = False) -> None:
        self._pending_lobby_join = None
        self._member_join_info = None
        if self.lobby is None:
            for conn in list(self.lobby_conns):
                self._close_lobby_conn(conn, "leave")
            self._emit_lobby()
            return
        is_host = bool(self.lobby.get("is_host"))
        self.lobby = None
        if is_host:
            for conn, info in list(self.lobby_conns.items()):
                if info.get("joined"):
                    self._send_lobby(conn, {"type": "lobby_closed"})
                    info["joined"] = False
                    self._lobby_close_soon(conn)
                else:
                    self._close_lobby_conn(conn, "lobby closed")
            if self.lobby_listen_handle is not None and self.net:
                try:
                    self.net.release_listen(self.lobby_listen_handle)
                except Exception:
                    pass
                self.lobby_listen_handle = None
            for key in list(self.shares):
                self._stop_share(key, quiet=True)
        else:
            for conn, info in list(self.lobby_conns.items()):
                self._send_lobby(conn, {"type": "leave"})
                self._close_lobby_conn(conn, "leave")
            self._stop_join(quiet=True)
        self._publish_presence(force=True)
        self._emit_lobby()
        self._publish_status(force=True)
        if not quiet:
            self.log("info", "Вы вышли из лобби")

    def _lobby_chat(self, text: str) -> None:
        text = _clean_chat(text, 500)
        if not text or not self.lobby:
            return
        if self.lobby.get("is_host"):
            self._add_chat_message(self.net.my_steamid, self.net.my_name, text)
            self._sync_lobby()
        else:
            for conn, info in list(self.lobby_conns.items()):
                if info["role"] == "member" and info.get("joined"):
                    self._send_lobby(conn, {"type": "chat", "text": text})

    def _lobby_kick(self, steamid: int, ban: bool) -> None:
        if not self.lobby or not self.lobby.get("is_host"):
            return
        if not steamid or steamid == self.net.my_steamid:
            return
        if ban:
            self._banned.add(steamid)
        for conn, info in list(self.lobby_conns.items()):
            if int(info.get("peer") or 0) == steamid:
                self._send_lobby(conn, {"type": "kicked", "banned": ban})
                info["joined"] = False
                self._lobby_close_soon(conn)
        before = len(self.lobby["members"])
        self.lobby["members"] = [m for m in self.lobby["members"] if m["id"] != steamid]
        if len(self.lobby["members"]) != before:
            name = self.net.name_of(steamid)
            self.log("info", f"{name} исключён из лобби" + (" (бан)" if ban else ""))
            self._add_system_message(f"{name} исключён" + (" и забанен" if ban else ""))
            self._sync_lobby()

    # ------------------------------------------------------------- приглашения
    def _ensure_invite_listener(self) -> None:
        if (self.transport != "p2p" or self.net is None
                or self.invite_listen_handle is not None):
            return
        try:
            self.invite_listen_handle = self.net.listen_p2p(INVITE_VPORT)
        except SteamError as exc:
            self.invite_listen_handle = None
            self.log("warn", f"Приглашения недоступны: {exc}")

    def _lobby_invite(self, steamid: int) -> None:
        if not self.lobby or not self.lobby.get("is_host") or self.net is None:
            return
        if not steamid or steamid == self.net.my_steamid:
            return
        lobby = self.lobby
        payload = {
            "type": "invite",
            "code": lobby["code"],
            "host_id": int(lobby["host_id"]),
            "host_name": str(lobby.get("host_name") or self.net.my_name),
            "locked": bool(lobby.get("password_hash") or lobby.get("locked")),
        }
        text = f"Sidelane: приглашаю в лобби {lobby['code']}"
        if payload["locked"]:
            text += " (под паролем)"
        sender = getattr(self.net, "send_friend_message", None)
        if sender is not None:
            try:
                sender(int(steamid), text)
            except Exception:
                pass
        if self.transport != "p2p":
            self.events.put(("invite_sent", {"steamid": int(steamid), "ok": True,
                                             "error": ""}))
            return
        try:
            conn = self.net.connect_p2p(int(steamid), INVITE_VPORT)
        except SteamError as exc:
            self.events.put(("invite_sent", {"steamid": int(steamid), "ok": False,
                                             "error": str(exc)}))
            self.log("warn", f"Не удалось пригласить {self.net.name_of(int(steamid))}: {exc}")
            return
        info = {
            "role": "outgoing",
            "peer": int(steamid),
            "buf": bytearray(),
            "out": bytearray(),
            "created": time.monotonic(),
            "sent": False,
            "failed": False,
            "close_at": None,
        }
        info["out"] += (json.dumps(payload, ensure_ascii=False,
                                   separators=(",", ":")) + "\n").encode("utf-8")
        self._invite_conns[conn] = info
        self.log("info", f"Приглашаю {self.net.name_of(int(steamid))} в лобби…")

    def _on_invite_incoming(self, conn: int, peer: int) -> None:
        if self.net is None:
            return
        if peer and not self.net.is_friend(peer):
            self.net.close(conn, linger=False)
            return
        self._invite_conns[conn] = {
            "role": "incoming",
            "peer": int(peer),
            "buf": bytearray(),
            "out": bytearray(),
            "created": time.monotonic(),
            "sent": False,
            "failed": False,
            "close_at": None,
        }

    def _close_invite_conn(self, conn: int, reason: str = "", linger: bool = True) -> None:
        info = self._invite_conns.pop(conn, None)
        if info is None:
            return
        if self.net is not None:
            try:
                self.net.close(conn, linger=linger)
            except Exception:
                pass

    def _invite_failed(self, info: dict, reason: str) -> None:
        if info.get("failed") or info.get("sent"):
            return
        info["failed"] = True
        sid = int(info.get("peer") or 0)
        self.events.put(("invite_sent", {"steamid": sid, "ok": False, "error": reason}))
        name = self.net.name_of(sid) if self.net is not None else str(sid)
        self.log("warn", f"Приглашение для {name} не доставлено: {reason}")

    def _flush_invite(self, conn: int, info: dict) -> None:
        if not info["out"] or self.net is None:
            return
        if self.net.state(conn) != CONN_CONNECTED:
            return
        out = info["out"]
        while out:
            chunk = bytes(out[:4096])
            code = self.net.send(conn, chunk, SEND_RELIABLE_NO_NAGLE)
            if code == 25:
                break
            if code != 1:
                if info["role"] == "outgoing":
                    self._invite_failed(info, "не удалось отправить")
                self._close_invite_conn(conn, "не удалось отправить")
                return
            del out[:len(chunk)]
        if info["role"] == "outgoing" and not out and not info.get("sent"):
            info["sent"] = True
            info["close_at"] = time.monotonic() + 0.6
            sid = int(info.get("peer") or 0)
            self.events.put(("invite_sent", {"steamid": sid, "ok": True, "error": ""}))
            name = self.net.name_of(sid) if self.net is not None else str(sid)
            self.log("ok", f"Приглашение отправлено: {name}")

    def _drain_invite_inbox(self, conn: int, info: dict) -> None:
        if self.net is None:
            return
        try:
            messages = self.net.receive(conn)
        except Exception:
            messages = None
        if messages is None:
            return
        for raw in messages:
            info["buf"] += raw
            if len(info["buf"]) > 64 * 1024:
                self._close_invite_conn(conn, "слишком много данных")
                return
            while True:
                pos = info["buf"].find(b"\n")
                if pos < 0:
                    break
                line = bytes(info["buf"][:pos])
                del info["buf"][:pos + 1]
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if info["role"] == "incoming" and obj.get("type") == "invite":
                    code = str(obj.get("code") or "").strip().upper()
                    try:
                        host_id = int(obj.get("host_id") or 0)
                    except (TypeError, ValueError):
                        host_id = 0
                    if not code or not host_id:
                        continue
                    host_name = _clean_text(obj.get("host_name"), 40)
                    from_id = int(info.get("peer") or 0)
                    info["close_at"] = time.monotonic() + 0.2
                    invite = {
                        "code": code,
                        "host_id": host_id,
                        "host_name": host_name,
                        "locked": bool(obj.get("locked")),
                        "from": from_id,
                    }
                    who = host_name or (self.net.name_of(from_id) if self.net else str(from_id))
                    self.log("info", f"Приглашение в лобби {code} от {who}")
                    self.events.put(("invite", invite))

    def _step_invites(self) -> None:
        if not self._invite_conns or self.net is None:
            return
        now = time.monotonic()
        for conn, info in list(self._invite_conns.items()):
            if conn not in self._invite_conns:
                continue
            state = self.net.state(conn)
            if state == CONN_INVALID or state in TERMINAL_STATES:
                self._drain_invite_inbox(conn, info)
                if conn in self._invite_conns:
                    if info["role"] == "outgoing":
                        self._invite_failed(info, "друг не принял приглашение")
                    self._close_invite_conn(conn, linger=False)
                continue
            if state != CONN_CONNECTED:
                if now - info.get("created", now) > 12.0:
                    if info["role"] == "outgoing":
                        self._invite_failed(info, "нет ответа")
                    self._close_invite_conn(conn, linger=False)
                continue
            self._flush_invite(conn, info)
            if conn not in self._invite_conns:
                continue
            self._drain_invite_inbox(conn, info)
            if conn not in self._invite_conns:
                continue
            close_at = info.get("close_at")
            if close_at is not None and now >= close_at:
                self._close_invite_conn(conn, linger=True)

    def _add_chat_message(self, sid: int, name: str, text: str) -> None:
        if not self.lobby:
            return
        self._chat_seq += 1
        self.lobby.setdefault("messages", []).append({
            "id": self._chat_seq,
            "from": int(sid or 0),
            "name": _clean_text(name, 40) or "?",
            "text": text,
            "system": False,
            "time": time.strftime("%H:%M"),
        })
        self.lobby["messages"] = self.lobby["messages"][-100:]

    def _add_system_message(self, text: str) -> None:
        if not self.lobby:
            return
        self._chat_seq += 1
        self.lobby.setdefault("messages", []).append({
            "id": self._chat_seq,
            "from": 0,
            "name": "",
            "text": text,
            "system": True,
            "time": time.strftime("%H:%M"),
        })
        self.lobby["messages"] = self.lobby["messages"][-100:]

    # ------------------------------------------------------------- прямой транспорт
    def _direct_info(self) -> dict | None:
        if not self._direct_endpoints:
            return None
        return {
            "token": self._direct_token,
            "endpoints": [dict(ep) for ep in self._direct_endpoints],
        }

    def _direct_presence_string(self) -> str:
        info = self._direct_info()
        if not info:
            return ""
        endpoints = _format_endpoints(info["endpoints"][:4])
        if not endpoints:
            return ""
        return f"1|{info['token']}|{endpoints}"

    def _pick_direct_port(self) -> int:
        for port in range(DIRECT_PORT_BASE, DIRECT_PORT_BASE + DIRECT_PORT_TRIES):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
            finally:
                sock.close()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("0.0.0.0", 0))
            return int(sock.getsockname()[1])
        finally:
            sock.close()

    def _ensure_direct(self) -> None:
        want = self.transport == "p2p" and self.net is not None and bool(self.shares)
        if not want:
            self._stop_direct()
            return
        if self.direct_listen_handle is not None:
            return
        port = self._pick_direct_port()
        try:
            handle = self.net.listen_ip("0.0.0.0", port)
        except SteamError as exc:
            self.log("warn", f"Прямой приём не открылся: {exc}")
            return
        self.direct_listen_handle = handle
        self._direct_port = port
        self._direct_endpoints = [
            {"kind": "lan", "ip": ip, "port": port}
            for ip in nat.local_ipv4_addresses()
        ]
        self.log("info", f"Прямой приём открыт: UDP {port}"
                         + (f", LAN-адресов: {len(self._direct_endpoints)}"
                            if self._direct_endpoints else ""))
        threading.Thread(target=self._nat_worker, args=(port,), daemon=True).start()

    def _nat_worker(self, port: int) -> None:
        try:
            result = nat.map_udp(port)
        except Exception:  # noqa: BLE001
            result = None
        self._nat_queue.put((port, result))

    def _poll_nat(self) -> None:
        while True:
            try:
                port, result = self._nat_queue.get_nowait()
            except queue.Empty:
                return
            if port != self._direct_port or self.direct_listen_handle is None:
                continue
            if result is None:
                self.log("info", "UPnP недоступен — прямое подключение только в локальной сети")
                continue
            ext_ip, ext_port = result
            if not _valid_endpoint(ext_ip, int(ext_port)):
                continue
            if any(ep.get("kind") == "wan" and ep.get("ip") == ext_ip
                   and int(ep.get("port") or 0) == int(ext_port)
                   for ep in self._direct_endpoints):
                continue
            self._direct_endpoints.append(
                {"kind": "wan", "ip": ext_ip, "port": int(ext_port)})
            self._direct_mapped_port = port
            self.log("ok", f"Прямой доступ через UPnP: {ext_ip}:{ext_port} (UDP)")
            self._after_direct_changed()

    def _after_direct_changed(self) -> None:
        if self.lobby is not None and self.lobby.get("is_host"):
            self._sync_lobby()
        else:
            self._publish_presence(force=True)

    def _stop_direct(self) -> None:
        handle = self.direct_listen_handle
        self.direct_listen_handle = None
        self._direct_port = 0
        self._direct_endpoints = []
        if handle is not None and self.net is not None:
            try:
                self.net.release_listen(handle)
            except Exception:
                pass
        mapped = self._direct_mapped_port
        self._direct_mapped_port = 0
        if mapped:
            threading.Thread(target=nat.unmap_udp, args=(mapped,), daemon=True).start()
        for conn in list(self.direct_conns):
            self._close_direct_conn(conn)
        self._direct_presence_value = ""

    def _on_direct_incoming(self, conn: int) -> None:
        self.direct_conns[conn] = {
            "buf": bytearray(), "out": bytearray(), "created": time.monotonic(),
            "close_at": None, "probe": False,
        }

    def _close_direct_conn(self, conn: int, linger: bool = False) -> None:
        self.direct_conns.pop(conn, None)
        if self.net is not None:
            try:
                self.net.close(conn, linger=linger)
            except Exception:
                pass

    def _flush_direct_out(self, conn: int, info: dict) -> None:
        out = info["out"]
        while out:
            chunk = bytes(out[:4096])
            code = self.net.send(conn, chunk, SEND_RELIABLE_NO_NAGLE)
            if code == 25:
                break
            if code != 1:
                self._close_direct_conn(conn)
                return
            del out[:len(chunk)]
        if not out and info.get("probe"):
            info["close_at"] = time.monotonic() + 0.25

    def _step_direct(self) -> None:
        if not self.direct_conns:
            return
        now = time.monotonic()
        for conn, info in list(self.direct_conns.items()):
            if conn not in self.direct_conns:
                continue
            state = self.net.state(conn)
            if state == CONN_INVALID or state in TERMINAL_STATES:
                self._close_direct_conn(conn)
                continue
            if state != CONN_CONNECTED:
                if now - info["created"] > 6.0:
                    self._close_direct_conn(conn)
                continue
            if info["out"]:
                self._flush_direct_out(conn, info)
                if conn not in self.direct_conns:
                    continue
            if info.get("close_at") is not None:
                if now >= info["close_at"]:
                    self._close_direct_conn(conn, linger=True)
                continue
            try:
                messages = self.net.receive(conn)
            except Exception:
                messages = None
            if messages is None:
                self._close_direct_conn(conn)
                continue
            for message in messages:
                info["buf"] += message
                if len(info["buf"]) > 1024 and b"\n" not in info["buf"]:
                    self._close_direct_conn(conn)
                    break
            if conn not in self.direct_conns:
                continue
            if b"\n" not in info["buf"]:
                if now - info["created"] > 6.0 or len(info["buf"]) > 1024:
                    self._close_direct_conn(conn)
                continue
            pos = info["buf"].find(b"\n")
            line = bytes(info["buf"][:pos])
            leftover = bytes(info["buf"][pos + 1:])
            try:
                obj = json.loads(line.decode("utf-8"))
            except Exception:
                self._close_direct_conn(conn)
                continue
            self._handle_direct_hello(conn, info, obj, leftover)

    def _handle_direct_hello(self, conn: int, info: dict, obj: object,
                             leftover: bytes) -> None:
        if not isinstance(obj, dict):
            self._close_direct_conn(conn)
            return
        token = str(obj.get("k") or "")
        if not token or not hmac.compare_digest(token, self._direct_token):
            self._close_direct_conn(conn)
            return
        try:
            sid = int(obj.get("i") or 0)
        except (TypeError, ValueError):
            sid = 0
        if not sid or sid == self.net.my_steamid:
            self._close_direct_conn(conn)
            return
        share_key = str(obj.get("s") or "")
        share = self.shares.get(share_key)
        if share is None:
            self._close_direct_conn(conn)
            return
        if share.friends_only and not self.net.is_friend(sid):
            self.log("warn", f"Прямое подключение отклонено: SteamID {sid} не друг")
            self._close_direct_conn(conn)
            return
        kind = str(obj.get("t") or "")
        if kind == "p":
            pong = json.dumps({"t": "q", "u": obj.get("u")},
                              separators=(",", ":")).encode("utf-8") + b"\n"
            info["out"] += pong
            info["probe"] = True
            self._flush_direct_out(conn, info)
            return
        if kind != "d":
            self._close_direct_conn(conn)
            return
        try:
            if share.proto == "tcp":
                sock = socket.create_connection(("127.0.0.1", share.port), timeout=5)
                sock.setblocking(False)
            else:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.connect(("127.0.0.1", share.port))
                sock.setblocking(False)
        except OSError as exc:
            self.log("error", f"Нет локального сервера на 127.0.0.1:{share.port} ({exc})")
            self._close_direct_conn(conn)
            return
        link = Link(conn=conn, sock=sock, proto=share.proto, peer=sid,
                    share_key=share.key, direct=True, route_label="напрямую")
        if leftover:
            link.to_local += leftover
            link.down += len(leftover)
        self.direct_conns.pop(conn, None)
        self.links[conn] = link
        self.log("ok", f"{self.net.name_of(sid)} подключается к «{share.title}» напрямую")

    def _set_steam_route(self, join: Join, log_reason: str = "") -> None:
        ping = 0
        if self.lobby is not None and not self.lobby.get("is_host"):
            ping = int(self.lobby.get("host_ping") or 0)
        label = "через Steam" + (f" ({ping} мс)" if ping else "")
        join.route = {"kind": "steam", "rtt": ping, "label": label}
        if log_reason:
            name = self.net.name_of(join.friend) if self.net else str(join.friend)
            self.log("info", f"Маршрут до {name}: {label}{log_reason}")
        self._publish_status(force=True)

    def _start_join_probe(self, join: Join, direct: dict | None) -> None:
        direct = _normalize_direct(direct)
        join.direct = direct
        if direct is None:
            self._set_steam_route(join)
            return
        now = time.monotonic()
        share_key = f"{join.proto}:{join.port}"
        any_probe = False
        for ep in direct["endpoints"][:6]:
            ip = str(ep["ip"])
            port = int(ep["port"])
            kind = "wan" if ep.get("kind") == "wan" else "lan"
            nonce = secrets.token_hex(4)
            line = (json.dumps({
                "t": "p", "k": direct["token"], "s": share_key,
                "i": self.net.my_steamid, "u": nonce,
            }, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                conn = self.net.connect_ip(ip, port)
            except SteamError:
                continue
            self.route_probes[conn] = {
                "ip": ip, "port": port, "kind": kind, "line": line,
                "nonce": nonce, "created": now, "sent": 0.0,
            }
            any_probe = True
        if not any_probe:
            self._set_steam_route(join)
            return
        self._join_probe = {
            "join": join, "started": now, "first_ok": None, "hits": [],
        }
        name = self.net.name_of(join.friend) if self.net else str(join.friend)
        self.log("info", f"Проверяю маршруты до {name}…")

    def _fail_probe(self, conn: int) -> None:
        self.route_probes.pop(conn, None)
        if self.net is not None:
            try:
                self.net.close(conn, linger=False)
            except Exception:
                pass

    def _cancel_join_probe(self) -> None:
        self._join_probe = None
        for conn in list(self.route_probes):
            self._fail_probe(conn)

    def _step_route_probes(self) -> None:
        if not self.route_probes and self._join_probe is None:
            return
        now = time.monotonic()
        for conn, probe in list(self.route_probes.items()):
            if conn not in self.route_probes:
                continue
            state = self.net.state(conn)
            if state == CONN_INVALID or state in TERMINAL_STATES:
                self._fail_probe(conn)
                continue
            if now - probe["created"] > PROBE_TIMEOUT:
                self._fail_probe(conn)
                continue
            if state != CONN_CONNECTED:
                continue
            if not probe["sent"]:
                code = self.net.send(conn, probe["line"], SEND_RELIABLE_NO_NAGLE)
                if code == 25:
                    continue
                if code != 1:
                    self._fail_probe(conn)
                    continue
                probe["sent"] = now
                continue
            try:
                messages = self.net.receive(conn)
            except Exception:
                messages = None
            if messages is None:
                self._fail_probe(conn)
                continue
            got = False
            for raw in messages:
                for line in raw.split(b"\n"):
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line.decode("utf-8", "replace"))
                    except Exception:
                        continue
                    if (isinstance(obj, dict) and obj.get("t") == "q"
                            and obj.get("u") == probe["nonce"]):
                        got = True
            if got:
                rtt = max(1.0, (time.monotonic() - probe["sent"]) * 1000.0)
                self.route_probes.pop(conn, None)
                try:
                    self.net.close(conn, linger=False)
                except Exception:
                    pass
                if self._join_probe is not None:
                    self._join_probe["hits"].append({
                        "kind": probe["kind"], "ip": probe["ip"],
                        "port": probe["port"], "rtt": rtt,
                    })
                    if self._join_probe["first_ok"] is None:
                        self._join_probe["first_ok"] = now
        holder = self._join_probe
        if holder is None:
            return
        if self.join is not holder["join"]:
            self._cancel_join_probe()
            return
        now = time.monotonic()
        if (not self.route_probes
                or now - holder["started"] >= PROBE_TIMEOUT
                or (holder["hits"] and holder["first_ok"] is not None
                    and now - holder["first_ok"] >= PROBE_GRACE)):
            self._finish_join_probe()

    def _finish_join_probe(self) -> None:
        holder = self._join_probe
        self._join_probe = None
        if holder is None:
            return
        for conn in list(self.route_probes):
            self._fail_probe(conn)
        join = holder["join"]
        hits = holder["hits"]
        best = min(hits, key=lambda h: h["rtt"]) if hits else None
        steam_ping = 0
        if self.lobby is not None and not self.lobby.get("is_host"):
            steam_ping = int(self.lobby.get("host_ping") or 0)
        use_direct = bool(best) and not (
            steam_ping > 0 and best["rtt"] > steam_ping * 1.25 + 10.0
        )
        name = self.net.name_of(join.friend) if self.net else str(join.friend)
        if use_direct:
            label = "напрямую (LAN)" if best["kind"] == "lan" else "напрямую (интернет)"
            join.route = {
                "kind": "direct", "ip": best["ip"], "port": int(best["port"]),
                "endpoint_kind": best["kind"], "rtt": round(best["rtt"], 1),
                "token": str(join.direct.get("token") or "") if join.direct else "",
                "label": label,
            }
            self.log("ok", f"Маршрут до {name}: {label} · "
                           f"{best['ip']}:{best['port']} · {best['rtt']:.0f} мс")
        else:
            label = "через Steam" + (f" ({steam_ping} мс)" if steam_ping else "")
            join.route = {"kind": "steam", "rtt": steam_ping, "label": label}
            extra = ""
            if best:
                extra = f" (прямой был {best['rtt']:.0f} мс, Steam быстрее)"
            elif hits or holder["first_ok"] is not None:
                extra = ""
            else:
                extra = " (прямые адреса не ответили)"
            self.log("info", f"Маршрут до {name}: {label}{extra}")
        self._publish_status(force=True)

    # ------------------------------------------------------------- раздача
    def _after_shares_changed(self) -> None:
        self._ensure_direct()
        if self.lobby is not None and self.lobby.get("is_host"):
            self._sync_lobby()
        else:
            self._publish_presence(force=True)

    def _start_share(self, kwargs: dict) -> None:
        proto = str(kwargs.get("proto", "tcp")).lower()
        if proto not in ("tcp", "udp"):
            raise SteamError("Протокол должен быть tcp или udp")
        port = int(kwargs["port"])
        if not 0 < port < 65536:
            raise SteamError("Порт должен быть в диапазоне 1..65535")
        key = f"{proto}:{port}"
        if key in self.shares:
            raise SteamError(f"Порт {proto.upper()} {port} уже раздаётся")

        friends_only = bool(kwargs.get("friends_only", True))
        ip_listen = kwargs.get("ip_listen")

        if self.transport == "ip":
            if not ip_listen:
                raise SteamError("Для отладочного режима нужен ip_listen")
            handle = self.net.listen_ip(ip_listen[0], int(ip_listen[1]))
            virtual_port = int(ip_listen[1])
        else:
            handle = None
            last_error: Exception | None = None
            for _ in range(8):
                self._vport_seq += 1
                virtual_port = SHARE_VPORT_BASE + self._vport_seq
                if virtual_port in (LOBBY_VPORT, INVITE_VPORT):
                    continue
                try:
                    handle = self.net.listen_p2p(virtual_port)
                    break
                except SteamError as exc:
                    last_error = exc
            if handle is None:
                raise SteamError(f"Не удалось открыть listen-сокет Steam: {last_error}")

        relay = self.net.relay_status()
        if relay != 100:
            if relay in (1, 2, 3, -10):
                self.log("info", "Сеть Steam (relay) ещё разогревается — порт уже слушается, "
                                 "подключения пойдут через несколько секунд.")
            else:
                self.log("warn", "Сеть Steam (relay) сейчас недоступна — порт уже слушается, "
                                 "подключения попробуют пойти напрямую.")

        share = Share(key=key, proto=proto, port=port, virtual_port=virtual_port,
                      listen_handle=handle, friends_only=friends_only)
        self.shares[key] = share
        self.share_by_handle[handle] = key
        game = game_name(proto, port)
        label = f"{game} — {proto.upper()} {port}" if game else f"{proto.upper()}-порт {port}"
        self.log("ok", f"Раздаю {label}"
                       f"{' (только друзьям)' if friends_only else ' (всем)'}")
        self.events.put(("share_started", {"key": key, "proto": proto, "port": port,
                                           "virtual_port": virtual_port,
                                           "name": share.title}))
        self._after_shares_changed()
        self._publish_status(force=True)

    def _stop_share(self, key: str, quiet: bool = False) -> None:
        share = self.shares.pop(key, None)
        if share is None:
            return
        for link in list(self.links.values()):
            if link.share_key == key:
                self._drop(link, None)
        self.share_by_handle.pop(share.listen_handle, None)
        if self.net is not None:
            try:
                self.net.release_listen(share.listen_handle)
            except Exception:
                pass
        if not quiet:
            self.log("info", f"Больше не раздаю {share.title} ({share.proto.upper()} {share.port})")
        self.events.put(("share_stopped", {"key": key}))
        self._after_shares_changed()
        self._publish_status(force=True)

    # ------------------------------------------------------------- подключение
    def _start_join(self, kwargs: dict) -> None:
        self._stop_join(quiet=True)
        proto = str(kwargs.get("proto", "tcp")).lower()
        if proto not in ("tcp", "udp"):
            raise SteamError("Протокол должен быть tcp или udp")
        port = int(kwargs["port"])
        if not 0 < port < 65536:
            raise SteamError("Порт должен быть в диапазоне 1..65535")
        friend = int(kwargs.get("friend") or 0)
        if self.transport == "p2p" and not friend:
            raise SteamError("Не указан SteamID друга")

        self.pending_join = {
            "proto": proto,
            "port": port,
            "friend": friend,
            "virtual_port": int(kwargs.get("virtual_port") or 0),
            "ip_target": kwargs.get("ip_target"),
            "bind": str(kwargs.get("bind") or "127.0.0.1"),
            "local_port": int(kwargs.get("local_port") or 0),
            "direct": _normalize_direct(kwargs.get("direct")),
            "relay_warned": False,
            "bind_warned": False,
        }
        self._activate_pending_join(force=True)

    def _activate_pending_join(self, force: bool = False) -> None:
        cfg = self.pending_join
        if cfg is None:
            return
        if not cfg.get("direct") and not self._relay_gate(cfg):
            if not cfg["relay_warned"]:
                cfg["relay_warned"] = True
                self.log("info", "Ждём готовности сети Steam (relay)…")
            return

        proto = cfg["proto"]
        bind = cfg["bind"]
        preferred = cfg["local_port"] or cfg["port"]
        try:
            local_port = find_free_port(proto, preferred, bind)
        except OSError as exc:
            self.pending_join = None
            raise SteamError(f"Не могу занять {bind}:{preferred} — {exc}") from exc

        sock_type = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
        listener = socket.socket(socket.AF_INET, sock_type)
        try:
            if proto == "tcp":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((bind, local_port))
            listener.setblocking(False)
            if proto == "tcp":
                listener.listen(64)
        except OSError as exc:
            listener.close()
            self.pending_join = None
            raise SteamError(
                f"Не могу занять {bind}:{local_port} ({exc}). "
                "Закройте игру или укажите другой локальный порт."
            ) from exc

        self.join = Join(proto=proto, port=cfg["port"], local_port=local_port,
                         friend=cfg["friend"], virtual_port=cfg["virtual_port"],
                         listener=listener, ip_target=cfg["ip_target"],
                         direct=cfg.get("direct"))
        self.join_up = 0
        self.join_down = 0
        self.by_addr.clear()
        self.pending_join = None

        if local_port != cfg["port"]:
            self.log("info", f"Порт {cfg['port']} занят — локально слушаю {local_port}")
        if self.transport == "ip":
            host, hport = self.join.ip_target
            self.log("ok", f"Отладка: подключаюсь к {host}:{hport} как к Steam-хосту")
        else:
            self.log("ok", f"Подключаюсь к {self.net.name_of(self.join.friend)} — "
                           f"{proto.upper()} {cfg['port']}")
        self.log("info", f"Теперь в игре подключайтесь к 127.0.0.1:{local_port}")
        self.events.put(("join_started", {
            "friend": self.join.friend, "proto": proto, "port": cfg["port"],
            "local_port": local_port, "name": self.net.name_of(self.join.friend),
        }))
        if self.transport == "p2p":
            self._start_join_probe(self.join, cfg.get("direct"))
        self._publish_status(force=True)

    def _stop_join(self, quiet: bool = False) -> None:
        self.pending_join = None
        self._cancel_join_probe()
        join = self.join
        if join is None:
            return
        for link in list(self.links.values()):
            if link.join:
                self._drop(link, None)
        try:
            join.listener.close()
        except OSError:
            pass
        self.join = None
        self.by_addr.clear()
        if not quiet:
            self.log("info", "Подключение к другу остановлено")
        self.events.put(("join_stopped", {}))
        self._publish_status(force=True)

    def _teardown_all(self) -> None:
        if self.lobby is not None or self._pending_lobby_join is not None:
            self._leave_lobby(quiet=True)
        for conn in list(self._invite_conns):
            self._close_invite_conn(conn, linger=False)
        for key in list(self.shares):
            self._stop_share(key, quiet=True)
        self._stop_join(quiet=True)
        self.links.clear()
        self.by_addr.clear()
        self.total_up = 0
        self.total_down = 0
        self.join_up = 0
        self.join_down = 0
        self.peer_up.clear()
        self.peer_down.clear()
        self._lobby_stats_at = 0.0
        self._lobby_ping_at = 0.0
        self._publish_status(force=True)

    # ------------------------------------------------------------------ шаг
    def _step(self) -> None:
        for conn, peer in self.net.take_accepted():
            self._on_incoming(conn, peer)
        for conn, code in self.net.take_closed():
            if conn in self.lobby_conns:
                # дочитываем последние сообщения, пришедшие вместе с закрытием
                info = self.lobby_conns[conn]
                self._drain_lobby_inbox(conn, info)
                if conn in self.lobby_conns:
                    self._on_lobby_closed(conn, code)
                continue
            self._on_closed(conn, code)

        self._step_lobby()
        self._step_invites()
        self._poll_nat()
        self._step_direct()
        self._step_route_probes()

        if self.join is not None:
            if self.join.proto == "tcp":
                self._accept_local_tcp()
            else:
                self._drain_local_udp()

        for link in list(self.links.values()):
            if link.closed:
                continue
            try:
                if link.proto == "tcp":
                    self._step_tcp(link)
                else:
                    self._step_udp(link)
            except OSError as exc:
                self._drop(link, f"сокет: {exc}")
        self._sweep_idle()

    def _who(self, link: Link) -> str:
        if link.addr:
            return f"{link.addr[0]}:{link.addr[1]}"
        if link.peer:
            return self.net.name_of(link.peer) if self.net else str(link.peer)
        return "клиент"

    def _on_incoming(self, conn: int, peer: int) -> None:
        handle = self.net.listen_of(conn)
        if self.invite_listen_handle is not None and handle == self.invite_listen_handle:
            self._on_invite_incoming(conn, peer)
            return
        if self.lobby_listen_handle is not None and handle == self.lobby_listen_handle:
            self._on_lobby_incoming(conn, peer)
            return
        if self.direct_listen_handle is not None and handle == self.direct_listen_handle:
            self._on_direct_incoming(conn)
            return
        key = self.share_by_handle.get(handle, "")
        share = self.shares.get(key)
        if share is None:
            self.net.close(conn, linger=False)
            return
        if share.friends_only and peer and not self.net.is_friend(peer):
            self.log("warn", f"Отклонён {self.net.name_of(peer)}: не в списке друзей")
            self.net.close(conn, linger=False)
            return
        try:
            if share.proto == "tcp":
                sock = socket.create_connection(("127.0.0.1", share.port), timeout=5)
                sock.setblocking(False)
            else:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.connect(("127.0.0.1", share.port))
                sock.setblocking(False)
        except OSError as exc:
            self.log("error", f"Нет локального сервера на 127.0.0.1:{share.port} ({exc})")
            self.net.close(conn, linger=False)
            return
        link = Link(conn=conn, sock=sock, proto=share.proto, peer=peer,
                    check_friend=(share.friends_only and not peer),
                    share_key=share.key)
        self.links[conn] = link
        self.log("ok", f"{self.net.name_of(peer)} подключается к «{share.title}» "
                       f"({share.proto.upper()} {share.port})")

    def _on_closed(self, conn: int, code: int) -> None:
        if conn in self.direct_conns:
            self._close_direct_conn(conn)
            return
        link = self.links.get(conn)
        if link is None:
            try:
                self.net.close(conn, linger=False)
            except Exception:
                pass
            return
        if code in (0, 1000):
            self.log("info", f"{self._who(link)}: соединение закрыто")
        else:
            self.log("warn", f"{self._who(link)}: {describe_end(code)}")
            if code == 3004:
                self.log("info", "Подсказка: у хоста этот порт сейчас не раздаётся.")
            elif code in (2002, 2006, 4003, 4005, 4006):
                self.log("info", "Подсказка: сеть Steam/relay не смогла пробить соединение — "
                                 "подождите пару секунд и попробуйте снова.")
            elif code >= 5000:
                self.log("info", "Подсказка: проверьте, что у второй стороны запущен "
                                 "Sidelane и вы в друзьях.")
        self._drop(link, None)

    def _connect_steam(self) -> tuple[int, bytes, str]:
        join = self.join
        if self.transport == "ip":
            host, port = join.ip_target
            return self.net.connect_ip(host, int(port)), b"", "IP"
        route = join.route or {}
        if route.get("kind") == "direct":
            conn = self.net.connect_ip(str(route["ip"]), int(route["port"]))
            hello = (json.dumps({
                "t": "d",
                "k": str(route.get("token") or ""),
                "s": f"{join.proto}:{join.port}",
                "i": self.net.my_steamid,
            }, separators=(",", ":")) + "\n").encode("utf-8")
            label = str(route.get("label") or "напрямую")
            return conn, hello, label
        return self.net.connect_p2p(join.friend, join.virtual_port), b"", "Steam"

    def _join_route_pending(self) -> bool:
        return (self.join is not None and self.join.route is None
                and self._join_probe is not None)

    def _accept_local_tcp(self) -> None:
        if self._join_route_pending():
            return
        for _ in range(32):
            try:
                sock, addr = self.join.listener.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            sock.setblocking(False)
            try:
                conn, preface, label = self._connect_steam()
            except SteamError as exc:
                self.log("error", str(exc))
                sock.close()
                continue
            self.links[conn] = Link(conn=conn, sock=sock, proto="tcp", join=True,
                                    peer=self.join.friend, preface=preface,
                                    direct=bool(preface), route_label=label)
            self.log("info", f"Локальный клиент {addr[0]}:{addr[1]} -> {label}")

    def _drain_local_udp(self) -> None:
        if self._join_route_pending():
            return
        for _ in range(256):
            try:
                data, addr = self.join.listener.recvfrom(65535)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            link = self.by_addr.get(addr)
            if link is None:
                try:
                    conn, preface, label = self._connect_steam()
                except SteamError as exc:
                    self.log("error", str(exc))
                    continue
                link = Link(conn=conn, sock=self.join.listener, proto="udp", addr=addr,
                            owns_sock=False, join=True, peer=self.join.friend,
                            preface=preface, direct=bool(preface), route_label=label)
                self.by_addr[addr] = link
                self.links[conn] = link
                self.log("info", f"UDP-клиент {addr[0]}:{addr[1]} -> {label}")
            if len(link.dgrams) < UDP_MAX_DGRAMS:
                link.dgrams.append(data)
            link.last_active = time.monotonic()

    # ---------------------------------------------------------------- TCP шаг
    def _step_tcp(self, link: Link) -> None:
        state = self.net.state(link.conn)
        if state in (CONN_INVALID,) or state in TERMINAL_STATES:
            self._drop(link, None)
            return
        if state != CONN_CONNECTED:
            return
        if not link.ready:
            if link.check_friend:
                link.check_friend = False
                actual = self.net.peer(link.conn)
                if actual and not self.net.is_friend(actual):
                    self._drop(link, f"{self.net.name_of(actual)}: не в списке друзей")
                    return
                if actual:
                    link.peer = actual
            link.ready = True
            suffix = f" ({link.route_label})" if link.route_label else ""
            self.log("ok", f"Туннель с {self._who(link)} установлен{suffix}")

        if link.preface:
            while link.preface and self.net.pending_reliable(link.conn) < PENDING_CAP:
                chunk = bytes(link.preface[:CHUNK])
                code = self.net.send(link.conn, chunk, SEND_RELIABLE_NO_NAGLE)
                if code == 25:
                    break
                if code != 1:
                    self._drop(link, f"не удалось отправить в Steam (EResult {code})")
                    return
                link.preface = link.preface[len(chunk):]
            if link.preface:
                return

        # локальный -> Steam
        if (not link.local_eof and len(link.to_steam) < MAX_BUFFER
                and self.net.pending_reliable(link.conn) < PENDING_CAP):
            try:
                data = link.sock.recv(CHUNK)
            except (BlockingIOError, InterruptedError):
                data = None
            except OSError:
                data = b""
            if data:
                link.to_steam += data
            elif data == b"":
                link.local_eof = True

        while link.to_steam:
            if self.net.pending_reliable(link.conn) >= PENDING_CAP:
                break
            chunk = bytes(link.to_steam[:CHUNK])
            code = self.net.send(link.conn, chunk, SEND_RELIABLE_NO_NAGLE)
            if code == 25:  # k_EResultLimitExceeded — буфер отправки полон
                break
            if code != 1:
                self._drop(link, f"не удалось отправить в Steam (EResult {code})")
                return
            link.up += len(chunk)
            del link.to_steam[:len(chunk)]

        if link.local_eof and not link.to_steam:
            self._drop(link, None, linger=True)
            return

        # Steam -> локальный
        messages = self.net.receive(link.conn)
        if messages is None:
            self._drop(link, None)
            return
        for message in messages:
            link.to_local += message
            link.down += len(message)
        if len(link.to_local) > MAX_BUFFER:
            self._drop(link, "получатель не успевает читать")
            return
        while link.to_local:
            try:
                sent = link.sock.send(link.to_local[:CHUNK])
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self._drop(link, "локальный сокет закрылся")
                return
            if sent <= 0:
                break
            del link.to_local[:sent]

    # ---------------------------------------------------------------- UDP шаг
    def _step_udp(self, link: Link) -> None:
        state = self.net.state(link.conn)
        if state == CONN_INVALID or state in TERMINAL_STATES:
            self._drop(link, None)
            return
        if state != CONN_CONNECTED:
            if len(link.dgrams) > UDP_MAX_DGRAMS:
                del link.dgrams[: len(link.dgrams) - UDP_MAX_DGRAMS]
            return
        if not link.ready:
            if link.check_friend:
                link.check_friend = False
                actual = self.net.peer(link.conn)
                if actual and not self.net.is_friend(actual):
                    self._drop(link, f"{self.net.name_of(actual)}: не в списке друзей")
                    return
                if actual:
                    link.peer = actual
            link.ready = True
            suffix = f" ({link.route_label})" if link.route_label else ""
            self.log("ok", f"UDP-туннель с {self._who(link)} установлен{suffix}")

        if link.preface:
            while link.preface and self.net.pending_reliable(link.conn) < PENDING_CAP:
                chunk = bytes(link.preface[:CHUNK])
                code = self.net.send(link.conn, chunk, SEND_RELIABLE_NO_NAGLE)
                if code == 25:
                    break
                if code != 1:
                    self._drop(link, f"не удалось отправить в Steam (EResult {code})")
                    return
                link.preface = link.preface[len(chunk):]
            if link.preface:
                return

        messages = self.net.receive(link.conn)
        if messages is None:
            self._drop(link, None)
            return
        for message in messages:
            link.down += len(message)
            link.last_active = time.monotonic()
            try:
                if link.addr:
                    link.sock.sendto(message, link.addr)
                else:
                    link.sock.send(message)
            except OSError:
                pass

        while link.dgrams:
            datagram = link.dgrams.pop(0)
            self._udp_send(link, datagram)

        if link.owns_sock:
            for _ in range(64):
                try:
                    datagram = link.sock.recv(65535)
                except (BlockingIOError, InterruptedError):
                    break
                except OSError:
                    break
                if not datagram:
                    break
                self._udp_send(link, datagram)
                link.last_active = time.monotonic()

    def _udp_send(self, link: Link, datagram: bytes) -> None:
        code = self.net.send(link.conn, datagram, SEND_UNRELIABLE_NO_DELAY)
        if code == 25:
            # не влезло в один пакет — отправим надёжно, лучше так, чем никак
            code = self.net.send(link.conn, datagram, SEND_RELIABLE)
        if code in (1, 25):
            link.up += len(datagram)

    def _sweep_idle(self) -> None:
        now = time.monotonic()
        for link in list(self.links.values()):
            if link.proto == "udp" and link.addr and now - link.last_active > UDP_IDLE_TIMEOUT:
                self._drop(link, "UDP-клиент молчит, закрываю")

    def _drop(self, link: Link, reason: str | None, linger: bool = False) -> None:
        if link.closed:
            return
        link.closed = True
        self.total_up += link.up
        self.total_down += link.down
        if link.share_key:
            share = self.shares.get(link.share_key)
            if share is not None:
                share.up += link.up
                share.down += link.down
        if link.join:
            self.join_up += link.up
            self.join_down += link.down
        if link.peer:
            self.peer_up[link.peer] = self.peer_up.get(link.peer, 0) + link.up
            self.peer_down[link.peer] = self.peer_down.get(link.peer, 0) + link.down
        self.links.pop(link.conn, None)
        if link.addr:
            self.by_addr.pop(link.addr, None)
        if self.net is not None:
            try:
                self.net.close(link.conn, linger=linger)
            except Exception:
                pass
        if link.owns_sock:
            try:
                link.sock.close()
            except OSError:
                pass
        link.to_local.clear()
        link.to_steam.clear()
        link.dgrams.clear()
        if reason:
            self.log("warn", f"{self._who(link)}: {reason}")

    # ------------------------------------------------------------- присутствие
    def _presence_string(self) -> str:
        if not self.net:
            return ""
        if self.lobby is not None:
            lobby = self.lobby
            role = "h" if lobby.get("is_host") else "m"
            items: list[str] = []
            if role == "h":
                for share in self.shares.values():
                    title = _clean_text(share.title, 40)
                    items.append(f"{share.proto}:{share.port}:{title}:{share.virtual_port}")
            host_name = _clean_text(lobby.get("host_name") or self.net.my_name, 40)
            locked = "1" if (lobby.get("password_hash") or lobby.get("locked")) else "0"
            value = (f"3|{lobby['code']}|{lobby['host_id']}|{role}|{host_name}|"
                     f"{locked}|{';'.join(items)}")
            return value[:PRESENCE_LIMIT]
        items = []
        for share in self.shares.values():
            title = _clean_text(share.title, 40)
            items.append(f"{share.proto}:{share.port}:{title}:{share.virtual_port}")
        name = _clean_text(self.net.my_name, 40)
        return ("1|" + name + "|" + ";".join(items))[:PRESENCE_LIMIT]

    def _publish_presence(self, force: bool = False) -> None:
        if force:
            self._last_presence = 0.0
        self._maybe_publish_presence()

    def _maybe_publish_presence(self) -> None:
        if self.transport != "p2p" or not self.net:
            return
        now = time.monotonic()
        value = self._presence_string()
        changed = value != self._presence_value
        if not changed and now - self._last_presence < PRESENCE_EVERY:
            return
        self._last_presence = now
        if self.net.set_presence(value):
            self._presence_value = value
        direct_value = self._direct_presence_string()
        if direct_value and direct_value != self._direct_presence_value:
            if self.net.set_presence(direct_value, key="sidelane_direct"):
                self._direct_presence_value = direct_value

    def _read_friend_presence(self) -> None:
        if self.transport != "p2p" or not self.net:
            return
        now = time.monotonic()
        if now - self._last_presence_read < PRESENCE_READ_EVERY:
            return
        self._last_presence_read = now
        result: dict[int, dict] = {}
        for friend in self._friends:
            sid = int(friend["id"])
            if not friend["state"]:
                continue
            raw = self.net.friend_presence(sid)
            parsed = parse_presence(raw)
            self.net.request_friend_presence(sid)
            raw2 = self.net.friend_presence(sid)
            parsed2 = parse_presence(raw2) or parsed
            raw_direct = self.net.friend_presence(sid, key="sidelane_direct")
            direct = parse_direct_presence(raw_direct)
            result[sid] = {
                "id": sid,
                "name": friend["name"],
                "state": friend["state"],
                "sidelane": parsed2 is not None,
                "shares": parsed2["shares"] if parsed2 else [],
                "lobby": parsed2.get("lobby") if parsed2 else None,
                "direct": direct,
                "online": True,
            }
        self._presence = result
        changed = result != self._presence_sent
        if changed or not self._presence_sent:
            self._presence_sent = {k: dict(v) for k, v in result.items()}
            self.events.put(("presence", result))
        self._maybe_fetch_avatars()

    def _maybe_fetch_avatars(self) -> None:
        """Подтянуть аватары из Steam для себя и друзей в сети (по одному разу)."""
        if (self.transport != "p2p" or not self.net
                or not getattr(self.net, "connected", True)):
            return
        fetch = getattr(self.net, "friend_avatar", None)
        if fetch is None:
            return
        wanted = [self.net.my_steamid]
        wanted += [int(f["id"]) for f in self._friends if f.get("state")]
        changed = False
        for sid in wanted:
            if sid in self._avatars:
                continue
            data = fetch(sid)
            if data is not None:
                self._avatars[sid] = data
                changed = True
        if changed:
            self.events.put(("avatars", dict(self._avatars)))

    # ------------------------------------------------------------- телеметрия
    def _maybe_refresh_friends(self) -> None:
        now = time.monotonic()
        if self._friends_pending or now - self._last_friends > FRIENDS_EVERY:
            self._friends_pending = False
            self._last_friends = now
            try:
                friends = self.net.friends()
            except Exception:
                return
            changed = [(f["id"], f["name"], f["state"]) for f in friends] != \
                      [(f["id"], f["name"], f["state"]) for f in self._friends]
            self._friends = friends
            if changed:
                self.events.put(("friends", friends))
                self._last_presence_read = 0.0
            self._maybe_fetch_avatars()

    def _publish_status(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_status < 0.4:
            return
        self._last_status = now
        active = [link for link in self.links.values() if not link.closed]

        peer_ids = set(self.peer_up) | set(self.peer_down) | {link.peer for link in active if link.peer}
        peers: dict[int, dict] = {}
        for sid in peer_ids:
            mine = [link for link in active if link.peer == sid]
            peers[int(sid)] = {
                "up": self.peer_up.get(sid, 0) + sum(link.up for link in mine),
                "down": self.peer_down.get(sid, 0) + sum(link.down for link in mine),
                "conns": len(mine),
            }

        shares = []
        for share in self.shares.values():
            mine = [link for link in active if link.share_key == share.key]
            shares.append({
                "key": share.key,
                "proto": share.proto,
                "port": share.port,
                "name": share.title,
                "virtual_port": share.virtual_port,
                "connections": len(mine),
                "up": share.up + sum(link.up for link in mine),
                "down": share.down + sum(link.down for link in mine),
            })

        join = None
        if self.join is not None:
            mine = [link for link in active if link.join]
            route = self.join.route
            join = {
                "proto": self.join.proto,
                "port": self.join.port,
                "local_port": self.join.local_port,
                "friend": self.join.friend,
                "name": self.net.name_of(self.join.friend),
                "connections": len(mine),
                "up": self.join_up + sum(link.up for link in mine),
                "down": self.join_down + sum(link.down for link in mine),
                "route": dict(route) if route else None,
            }

        up = self.total_up + sum(link.up for link in active)
        down = self.total_down + sum(link.down for link in active)
        self.events.put((
            "status",
            {
                "shares": shares,
                "join": join,
                "peers": peers,
                "up": up,
                "down": down,
                "relay": self.net.relay_status() if self.net else 0,
                "waiting_relay": bool(self.pending_join or self._pending_lobby_join),
                "presence": self._presence_value,
            },
        ))


def human_bytes(value: int) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} ГБ"
