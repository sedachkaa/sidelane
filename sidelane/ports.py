"""Поиск локально запущенных серверов игр.

Windows: таблицы TCP/UDP через iphlpapi (без psutil и внешних зависимостей).
Другие ОС: psutil, если он установлен.

Задача — показать в окне «вот что у тебя сейчас слушает и похоже на игру»,
чтобы раздать порт одним кликом.
"""

from __future__ import annotations

import ctypes
import socket
import sys
from ctypes import wintypes

IS_WINDOWS = sys.platform.startswith("win")

# (протокол, порт) -> название игры. Только типовые порты серверов.
KNOWN_PORTS: dict[tuple[str, int], str] = {
    ("tcp", 25565): "Minecraft (Java)",
    ("tcp", 25566): "Minecraft (Java)",
    ("tcp", 25567): "Minecraft (Java)",
    ("tcp", 25575): "Minecraft RCON",
    ("udp", 19132): "Minecraft Bedrock",
    ("udp", 19133): "Minecraft Bedrock",
    ("tcp", 7777): "Terraria",
    ("udp", 7777): "Terraria",
    ("tcp", 7776): "Terraria",
    ("udp", 34197): "Factorio",
    ("udp", 2456): "Valheim",
    ("udp", 2457): "Valheim",
    ("udp", 2458): "Valheim",
    ("udp", 10999): "Don't Starve Together",
    ("udp", 10888): "Don't Starve Together",
    ("udp", 27015): "CS2 / Source",
    ("udp", 27016): "CS2 / Source",
    ("udp", 27017): "CS2 / Source",
    ("udp", 8211): "Palworld",
    ("udp", 8212): "Palworld",
    ("udp", 26900): "7 Days to Die",
    ("udp", 26901): "7 Days to Die",
    ("udp", 16261): "Project Zomboid",
    ("udp", 16262): "Project Zomboid",
    ("udp", 9050): "Project Zomboid (Steam)",
    ("udp", 30000): "Rust",
    ("udp", 28015): "Rust",
    ("udp", 28016): "Rust",
    ("udp", 25565): "Minecraft (UDP)",
    ("tcp", 8080): "",
    ("udp", 4380): "Steam (голос)",
    ("udp", 27031): "Steam Remote Play",
    ("udp", 27036): "Steam Remote Play",
}

# exe -> игра. Если порт нестандартный, но процесс — игра, всё равно покажем.
PROCESS_GAMES: dict[str, str] = {
    "javaw.exe": "Minecraft (Java)",
    "java.exe": "Minecraft (Java)",
    "minecraft.windows.exe": "Minecraft Bedrock",
    "bedrock_server.exe": "Minecraft Bedrock Server",
    "terraria.exe": "Terraria",
    "tmodloader.exe": "tModLoader",
    "factorio.exe": "Factorio",
    "valheim.exe": "Valheim",
    "dontstarve_steam.exe": "Don't Starve Together",
    "cs2.exe": "Counter-Strike 2",
    "palworld.exe": "Palworld",
    "7daystodie.exe": "7 Days to Die",
    "projectzomboid64.exe": "Project Zomboid",
    "rustclient.exe": "Rust",
    "stardew valley.exe": "Stardew Valley",
    "stardewvalley.exe": "Stardew Valley",
    "enshrouded.exe": "Enshrouded",
    "sons of the forest.exe": "Sons of the Forest",
    "grounded.exe": "Grounded",
    "vrising.exe": "V Rising",
    "corekeeper.exe": "Core Keeper",
    "astroneer.exe": "Astroneer",
    "raft.exe": "Raft",
}

# Служебные процессы: их порты в список «другие» не попадают.
SYSTEM_PROCESSES = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "winlogon.exe", "svchost.exe",
    "spoolsv.exe", "explorer.exe", "dllhost.exe", "sihost.exe", "taskhostw.exe",
    "searchindexer.exe", "ctfmon.exe", "fontdrvhost.exe", "dwm.exe",
    "audiodg.exe", "runtimebroker.exe", "shellexperiencehost.exe",
    "startmenuexperiencehost.exe", "searchapp.exe", "textinputhost.exe",
    "securityhealthservice.exe", "mpdefendercoreservice.exe",
    "nvcontainer.exe", "nvsphelper64.exe", "nvidia share.exe",
    "steam.exe", "steamwebhelper.exe", "steamservice.exe", "gameoverlayui.exe",
    "python.exe", "pythonw.exe", "sidelane.exe", "sidelane-setup.exe",
    "msedge.exe", "chrome.exe", "firefox.exe", "opera.exe", "brave.exe",
    "discord.exe", "spotify.exe", "telegram.exe", "slack.exe", "zoom.exe",
    "code.exe", "devenv.exe", "pycharm64.exe", "idea64.exe",
    "wmplayer.exe", "vlc.exe", "obs64.exe", "onedrive.exe", "dropbox.exe",
}


def _known(proto: str, port: int, process: str) -> str:
    game = KNOWN_PORTS.get((proto, port))
    if game:
        return game
    proc = (process or "").lower()
    return PROCESS_GAMES.get(proc, "")


# ------------------------------------------------------------------ Windows
if IS_WINDOWS:
    from ctypes import POINTER, byref, create_string_buffer, create_unicode_buffer

    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    UDP_TABLE_OWNER_PID = 1
    ERROR_INSUFFICIENT_BUFFER = 122
    NO_ERROR = 0

    class MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    class MIB_UDPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    _iphlpapi.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p, POINTER(wintypes.DWORD), wintypes.BOOL,
        wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
    ]
    _iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD
    _iphlpapi.GetExtendedUdpTable.argtypes = [
        ctypes.c_void_p, POINTER(wintypes.DWORD), wintypes.BOOL,
        wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
    ]
    _iphlpapi.GetExtendedUdpTable.restype = wintypes.DWORD

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _pid_cache: dict[int, str] = {}

    def _process_of(pid: int) -> str:
        if pid in _pid_cache:
            return _pid_cache[pid]
        name = ""
        if pid and pid != 4:
            handle = _kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if handle:
                try:
                    size = wintypes.DWORD(1024)
                    buf = create_unicode_buffer(1024)
                    if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, byref(size)):
                        name = buf.value.rsplit("\\", 1)[-1]
                finally:
                    _kernel32.CloseHandle(handle)
        _pid_cache[pid] = name
        return name

    def _table(kind: str) -> list[tuple[int, int]]:
        """Вернуть [(порт, pid)] из таблицы слушающих TCP или занятых UDP."""
        if kind == "tcp":
            func = _iphlpapi.GetExtendedTcpTable
            table_class = TCP_TABLE_OWNER_PID_LISTENER
        else:
            func = _iphlpapi.GetExtendedUdpTable
            table_class = UDP_TABLE_OWNER_PID

        size = wintypes.DWORD(0)
        func(None, byref(size), False, AF_INET, table_class, 0)
        if size.value == 0:
            return []
        buf = create_string_buffer(size.value)
        rc = func(buf, byref(size), False, AF_INET, table_class, 0)
        if rc not in (NO_ERROR, ERROR_INSUFFICIENT_BUFFER):
            return []

        count = int.from_bytes(buf.raw[0:4], "little")
        if kind == "tcp":
            row = MIB_TCPROW_OWNER_PID
        else:
            row = MIB_UDPROW_OWNER_PID
        offset = 4
        stride = ctypes.sizeof(row)
        result: list[tuple[int, int]] = []
        for i in range(count):
            data = buf.raw[offset + i * stride: offset + (i + 1) * stride]
            if len(data) < stride:
                break
            item = row.from_buffer_copy(data)
            port = socket.ntohs(item.dwLocalPort & 0xFFFF)
            if port:
                result.append((port, int(item.dwOwningPid)))
        return result

    def _raw_ports() -> list[tuple[str, int, int]]:
        rows: list[tuple[str, int, int]] = []
        try:
            for port, pid in _table("tcp"):
                rows.append(("tcp", port, pid))
        except Exception:
            pass
        try:
            for port, pid in _table("udp"):
                rows.append(("udp", port, pid))
        except Exception:
            pass
        return rows

else:  # Linux / SteamOS
    def _raw_ports() -> list[tuple[str, int, int]]:
        rows: list[tuple[str, int, int]] = []
        try:
            import psutil  # noqa: WPS433

            for conn in psutil.net_connections(kind="inet"):
                proto = "tcp" if conn.type == socket.SOCK_STREAM else "udp"
                if conn.status == psutil.CONN_LISTEN or proto == "udp":
                    if conn.laddr and conn.pid:
                        rows.append((proto, int(conn.laddr.port), int(conn.pid)))
            return rows
        except Exception:
            pass
        # без psutil — читаем /proc
        try:
            for proto, path in (("tcp", "/proc/net/tcp"), ("udp", "/proc/net/udp")):
                with open(path, encoding="ascii", errors="ignore") as fh:
                    next(fh, None)
                    for line in fh:
                        parts = line.split()
                        if len(parts) < 10:
                            continue
                        if proto == "tcp" and parts[3] != "0A":  # LISTEN
                            continue
                        port = int(parts[1].rsplit(":", 1)[1], 16)
                        pid = 0
                        inode = parts[9]
                        # поиск pid по inode слишком дорог — оставим без имени
                        rows.append((proto, port, pid))
                        _ = inode
        except OSError:
            pass
        return rows

    def _process_of(pid: int) -> str:
        if not pid:
            return ""
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="ignore") as fh:
                return fh.read().strip()
        except OSError:
            return ""


def game_name(proto: str, port: int, process: str = "") -> str:
    return _known(proto, port, process)


def detect(include_other: bool = True, limit: int = 120) -> list[dict]:
    """Список локальных слушающих портов с процессами и распознанными играми.

    Сначала известные игры, затем остальные порты пользовательских процессов.
    """
    seen: set[tuple[str, int]] = set()
    known: list[dict] = []
    other: list[dict] = []

    for proto, port, pid in _raw_ports():
        if (proto, port) in seen:
            continue
        seen.add((proto, port))
        process = _process_of(pid)
        low = process.lower()
        if not process and not _known(proto, port, ""):
            continue
        if low in SYSTEM_PROCESSES:
            continue
        if port < 1024:
            continue
        game = _known(proto, port, process)
        item = {
            "proto": proto,
            "port": port,
            "pid": pid,
            "process": process,
            "game": game,
            "known": bool(game),
        }
        if game:
            known.append(item)
        elif include_other and process:
            other.append(item)

    known.sort(key=lambda x: (x["port"], x["proto"]))
    other.sort(key=lambda x: (x["port"], x["proto"]))
    return (known + other)[:limit]


def find_free_port(proto: str, preferred: int, bind: str = "127.0.0.1",
                   tries: int = 80) -> int:
    """Свободен ли порт; если занят — следующий свободный."""
    for offset in range(tries):
        port = preferred + offset
        if port > 65535:
            break
        sock_type = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
        sock = socket.socket(socket.AF_INET, sock_type)
        try:
            if proto == "tcp":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind, port))
            return port
        except OSError:
            continue
        finally:
            sock.close()
    raise OSError(f"нет свободного порта начиная с {preferred}")
