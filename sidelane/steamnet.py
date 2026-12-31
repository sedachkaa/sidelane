"""Обёртка над Steamworks (ctypes) — только официальный flat-API steam_api64.dll.

Что используется:
  * SteamAPI_Init / SteamAPI_Shutdown / SteamAPI_RunCallbacks
  * ISteamNetworkingSockets  — P2P-соединения через сеть Steam (SDR, relay)
  * ISteamNetworkingUtils    — InitRelayNetworkAccess, колбэки статусов соединений
  * ISteamFriends / ISteamUser — список друзей, свой SteamID и ник

Никакого реверса клиента Steam: только публичный Steamworks API, как у любой игры.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import tempfile
import time
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    byref,
    c_bool,
    c_char_p,
    c_int,
    c_int32,
    c_uint8,
    c_uint32,
    c_uint64,
    c_void_p,
    create_string_buffer,
    string_at,
)
from pathlib import Path
from queue import Empty, SimpleQueue

IS_WINDOWS = sys.platform.startswith("win")
DLL_NAMES = ("steam_api64.dll",) if IS_WINDOWS else ("libsteam_api.so",)

_reinit_seq = 0


def _fresh_dll_copy(path: Path) -> Path:
    """Копия steam_api64.dll с уникальным именем.

    Steamworks SDK нельзя инициализировать повторно в том же загруженном
    модуле после SteamAPI_Shutdown. Свежая копия DLL даёт чистые глобальные
    переменные, поэтому переподключение после перезапуска Steam работает
    в том же процессе.
    """
    global _reinit_seq
    _reinit_seq += 1
    directory = Path(tempfile.gettempdir()) / "Sidelane"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for old in directory.glob("steam_api64_*.dll"):
            try:
                old.unlink()
            except OSError:
                pass
        target = directory / f"steam_api64_{os.getpid()}_{_reinit_seq}.dll"
        shutil.copyfile(path, target)
        return target
    except OSError:
        return path

# --- флаги отправки (ESteamNetworkingSocketsSendFlags) ---
SEND_UNRELIABLE = 0
SEND_UNRELIABLE_NO_DELAY = 2
SEND_RELIABLE = 8
SEND_RELIABLE_NO_NAGLE = 9

# --- состояния соединения (ESteamNetworkingConnectionState) ---
CONN_INVALID = -1
CONN_NONE = 0
CONN_CONNECTING = 1
CONN_FINDING_ROUTE = 2
CONN_CONNECTED = 3
CONN_CLOSED_BY_PEER = 4
CONN_PROBLEM_LOCAL = 5
TERMINAL_STATES = (CONN_CLOSED_BY_PEER, CONN_PROBLEM_LOCAL)

INVALID_CONN = 0xFFFFFFFF
INVALID_SOCKET = 0xFFFFFFFF

IDENTITY_TYPE_STEAMID = 16
IDENTITY_SIZE = 136

# --- конфигурация ISteamNetworkingUtils ---
# По умолчанию SteamNetworkingSockets ограничивает каждое соединение 256 КБ/с.
# Для игрового потока Minecraft этого мало: очередь растёт, а мелкие пакеты ждут
# за ней секундами. Поднимаем лимит с запасом (1 МБ/с) на все соединения.
NET_CONFIG_GLOBAL = 1
NET_CONFIG_INT32 = 1
NET_CONFIG_SEND_RATE_MIN = 10
NET_CONFIG_SEND_RATE_MAX = 11
STEAM_SEND_RATE = 1024 * 1024

FRIEND_FLAG_IMMEDIATE = 0x04

PERSONA_STATES = {
    0: "не в сети",
    1: "в сети",
    2: "занят",
    3: "отошёл",
    4: "спит",
    5: "хочет обменять",
    6: "хочет поиграть",
}

# Человеко-понятные расшифровки кодов закрытия (ESteamNetConnectionEnd)
END_CODE_TEXT = {
    0: "нет кода",
    1000: "ошибка приложения",
    2001: "Steam в офлайн-режиме",
    2002: "плохая связь с relay-серверами Steam",
    2003: "сервер не получил основной relay",
    2004: "неверная конфигурация сети",
    2005: "нет прав на сеть Steam",
    2006: "не удалось определить внешний адрес (NAT)",
    3001: "таймаут: удалённая сторона не отвечает",
    3002: "неверный сертификат удалённой стороны",
    3003: "партнёр не в сети Steam",
    3004: "у партнёра не запущен Sidelane (нет listen-сокета)",
    3006: "несовместимая версия протокола",
    4000: "внутренняя ошибка транспортного слоя",
    4001: "внутренняя ошибка SteamNetworking",
    4002: "таймаут соединения",
    4003: "нет связи с сетью Steam (relay ещё не готов)",
    4004: "нет relay-сессий для клиента",
    4005: "ошибка P2P-рандеву",
    4006: "NAT/фаервол не пускает P2P",
    4007: "партнёр не подтвердил соединение",
}


def describe_end(code: int) -> str:
    if not code:
        return "соединение закрыто"
    return f"{END_CODE_TEXT.get(code, 'код ' + str(code))} ({code})"


class SteamError(RuntimeError):
    pass


class SteamNetworkingIdentity(Structure):
    """136 байт, как в steamnetworkingtypes.h."""

    _fields_ = [("raw", c_uint8 * IDENTITY_SIZE)]

    @classmethod
    def for_steamid(cls, steamid: int) -> "SteamNetworkingIdentity":
        ident = cls()
        ident.raw[0:4] = IDENTITY_TYPE_STEAMID.to_bytes(4, "little")
        ident.raw[4:8] = (8).to_bytes(4, "little")
        ident.raw[8:16] = int(steamid).to_bytes(8, "little")
        return ident


class IPv4Addr(Structure):
    _fields_ = [("ip", c_uint8 * 16), ("port", ctypes.c_uint16)]

    @classmethod
    def for_host(cls, host: str, port: int) -> "IPv4Addr":
        addr = cls()
        parts = [int(p) for p in host.split(".")]
        addr.ip[10] = 0xFF
        addr.ip[11] = 0xFF
        addr.ip[12:16] = bytes(parts)
        addr.port = int(port)
        return addr


CONN_STATUS_CB = CFUNCTYPE(None, c_void_p)

# Смещения внутри SteamNetConnectionInfo_t (проверены на реальном steam_api64.dll)
_OFF_PEER = 8          # SteamNetworkingIdentity :: объединение m_steamID64
_OFF_LISTEN = 144      # m_hListenSocket
_OFF_STATE = 176       # m_eState
_OFF_END = 180         # m_nEndDebugMessage
_CB_HEADER = 8         # в колбэке структура info начинается с 8-го байта


def _autofind_steam_dll() -> Path | None:
    """Пытаемся найти steam_api64.dll в установленных играх — чтобы не просить копировать вручную."""
    roots: list[Path] = []
    if IS_WINDOWS:
        try:
            import winreg  # noqa: WPS433

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
            roots.append(steam)
        except Exception:
            for guess in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
                if Path(guess).exists():
                    roots.append(Path(guess))
    else:
        for guess in (Path.home() / ".steam/steam", Path.home() / ".local/share/Steam"):
            if guess.exists():
                roots.append(guess)

    libs: list[Path] = []
    for root in roots:
        vdf = root / "config" / "libraryfolders.vdf"
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                libs.append(Path(match.group(1).replace("\\\\", "\\")))
        except OSError:
            pass
        libs.append(root)

    for lib in libs:
        common = lib / "steamapps" / "common"
        if not common.is_dir():
            continue
        try:
            for pattern in ("*/" + DLL_NAMES[0], "*/*/" + DLL_NAMES[0], "*/*/*/" + DLL_NAMES[0]):
                for found in sorted(common.glob(pattern)):
                    return found
        except OSError:
            continue
    return None


class SteamNet:
    """Тонкая обёртка: соединения, друзья, отправка/приём сообщений."""

    def __init__(self, appid: int = 480, dll_path: str | None = None) -> None:
        self.appid = int(appid)
        self.dll_path = dll_path
        self.dll = None
        self.sns = None
        self.nutils = None
        self.friends_iface = None
        self.user_iface = None
        self.my_steamid = 0
        self.my_name = ""
        self.connected = False
        self._initialized = False
        self._is_running_fn = None

        self._events: SimpleQueue = SimpleQueue()
        self._conns: dict[int, dict] = {}
        self._accepted: list[tuple[int, int]] = []
        self._closed: list[tuple[int, int]] = []
        self._outgoing: set[int] = set()
        self._listens: set[int] = set()
        self._msg_buf = (c_void_p * 64)()
        self._cb_ref = None
        self._dll_dir_handle = None
        self._quick_status_fn = None
        self._realtime_status_fn = None
        self._friend_names: dict[int, str] = {}

    # ------------------------------------------------------------------ init
    def _find_dll(self) -> Path:
        candidates: list[Path] = []
        env = os.environ.get("SIDELANE_STEAM_DLL") or os.environ.get("PORTHOLE_STEAM_DLL")
        if env:
            candidates.append(Path(env))
        if self.dll_path:
            candidates.append(Path(self.dll_path))
        root = Path(__file__).resolve().parent.parent
        for directory in (root, Path.cwd(), Path(getattr(sys, "_MEIPASS", root))):
            for name in DLL_NAMES:
                candidates.append(directory / name)
        try:
            candidates.append(Path(sys.argv[0]).resolve().parent / DLL_NAMES[0])
        except OSError:
            pass
        try:
            candidates.append(Path(sys.executable).resolve().parent / DLL_NAMES[0])
        except OSError:
            pass
        for cand in candidates:
            if cand.is_file():
                return cand
        found = _autofind_steam_dll()
        if found:
            return found
        searched = "\n  ".join(str(c) for c in candidates)
        raise SteamError(
            "Не найден " + DLL_NAMES[0] + ".\n"
            "Положите его рядом с main.py (скопируйте из папки любой установленной игры,\n"
            "например ...\\steamapps\\common\\Stardew Valley\\steam_api64.dll)\n"
            "или скачайте Steamworks SDK.\nИскали:\n  " + searched
        )

    def _ensure_appid_file(self) -> None:
        """steam_appid.txt читается из текущего каталога. 480 = Spacewar, тестовое приложение."""
        targets = {Path.cwd(), Path(__file__).resolve().parent.parent}
        try:
            targets.add(Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                        else Path(sys.argv[0]).resolve().parent)
        except OSError:
            pass
        for directory in targets:
            target = directory / "steam_appid.txt"
            try:
                if not target.exists():
                    target.write_text(str(self.appid), encoding="ascii")
            except OSError:
                pass

    def _bind(self, name: str, restype=c_int, argtypes=()):
        fn = getattr(self.dll, name, None)
        if fn is None:
            return None
        fn.restype = restype
        fn.argtypes = list(argtypes)
        return fn

    def _iface(self, names: list[str]):
        for name in names:
            fn = getattr(self.dll, name, None)
            if fn is None:
                continue
            fn.restype = c_void_p
            fn.argtypes = []
            ptr = fn()
            if ptr:
                return ptr
        raise SteamError("В steam_api64.dll нет нужного интерфейса: " + names[0])

    def init(self, fresh_copy: bool = False) -> bool:
        # Если приложение запущено через Steam как «сторонняя игра», Steam выставляет
        # SteamAppId=идентификатор ярлыка. С ним SteamAPI_Init падает («app not owned»),
        # поэтому убираем их и используем appid из steam_appid.txt.
        for var in ("SteamAppId", "SteamGameId"):
            os.environ.pop(var, None)

        path = self._find_dll()
        if fresh_copy:
            path = _fresh_dll_copy(path)
        self._ensure_appid_file()
        if IS_WINDOWS:
            self._dll_dir_handle = os.add_dll_directory(str(path.parent))
            self.dll = ctypes.WinDLL(str(path))
        else:
            self.dll = ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)

        self._init_fn = self._bind("SteamAPI_Init", c_bool)
        self._shutdown_fn = self._bind("SteamAPI_Shutdown", None)
        self._run_callbacks = self._bind("SteamAPI_RunCallbacks", None)
        self._is_running_fn = self._bind("SteamAPI_IsSteamRunning", c_bool)

        # SteamAPI_Init обязан быть вызван ДО получения интерфейсов
        if not self._init_fn():
            raise SteamError(
                "SteamAPI_Init() вернул False.\n"
                "Проверьте: клиент Steam запущен и вы вошли в аккаунт,\n"
                "файл steam_appid.txt лежит рядом с main.py."
            )
        self._initialized = True

        self.user_iface = self._iface([f"SteamAPI_SteamUser_v{v:03d}" for v in range(25, 10, -1)])
        self.friends_iface = self._iface([f"SteamAPI_SteamFriends_v{v:03d}" for v in range(20, 12, -1)])
        self.sns = self._iface(
            [f"SteamAPI_SteamNetworkingSockets_SteamAPI_v{v:03d}" for v in range(13, 7, -1)]
        )
        self.nutils = self._iface(
            [f"SteamAPI_SteamNetworkingUtils_SteamAPI_v{v:03d}" for v in range(6, 0, -1)]
        )
        self.utils_iface = self._iface(
            [f"SteamAPI_SteamUtils_v{v:03d}" for v in range(12, 4, -1)]
        )

        P = c_void_p
        self._accept = self._bind(
            "SteamAPI_ISteamNetworkingSockets_AcceptConnection", c_int, (P, c_uint32)
        )
        self._create_listen_p2p = self._bind(
            "SteamAPI_ISteamNetworkingSockets_CreateListenSocketP2P", c_uint32, (P, c_int, c_int, P)
        )
        self._create_listen_ip = self._bind(
            "SteamAPI_ISteamNetworkingSockets_CreateListenSocketIP", c_uint32, (P, P, c_int, P)
        )
        self._connect_p2p = self._bind(
            "SteamAPI_ISteamNetworkingSockets_ConnectP2P", c_uint32, (P, P, c_int, c_int, P)
        )
        self._connect_ip = self._bind(
            "SteamAPI_ISteamNetworkingSockets_ConnectByIPAddress", c_uint32, (P, P, c_int, P)
        )
        self._close_conn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_CloseConnection", c_bool, (P, c_uint32, c_int, c_char_p, c_bool)
        )
        self._release_listen = self._bind(
            "SteamAPI_ISteamNetworkingSockets_ReleaseListenSocket", c_bool, (P, c_uint32)
        )
        self._send_fn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_SendMessageToConnection",
            c_int,
            (P, c_uint32, c_char_p, c_uint32, c_int, POINTER(c_uint64)),
        )
        self._recv_fn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_ReceiveMessagesOnConnection",
            c_int,
            (P, c_uint32, POINTER(c_void_p), c_int),
        )
        self._conn_info_fn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_GetConnectionInfo", c_bool, (P, c_uint32, P)
        )
        self._quick_status_fn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_GetQuickConnectionStatus", c_bool, (P, c_uint32, P)
        )
        self._realtime_status_fn = self._bind(
            "SteamAPI_ISteamNetworkingSockets_GetConnectionRealTimeStatus", c_bool, (P, c_uint32, P, P, c_int)
        )
        self._sns_run_callbacks = self._bind(
            "SteamAPI_ISteamNetworkingSockets_RunCallbacks", None, (P,)
        )
        self._msg_release = self._bind("SteamAPI_SteamNetworkingMessage_t_Release", None, (P,))

        self._get_steamid = self._bind("SteamAPI_ISteamUser_GetSteamID", c_uint64, (P,))
        self._logged_on = self._bind("SteamAPI_ISteamUser_BLoggedOn", c_bool, (P,))
        self._persona_name = self._bind("SteamAPI_ISteamFriends_GetPersonaName", c_char_p, (P,))
        self._friend_count = self._bind("SteamAPI_ISteamFriends_GetFriendCount", c_int, (P, c_int))
        self._friend_by_index = self._bind(
            "SteamAPI_ISteamFriends_GetFriendByIndex", c_uint64, (P, c_int, c_int)
        )
        self._friend_name = self._bind(
            "SteamAPI_ISteamFriends_GetFriendPersonaName", c_char_p, (P, c_uint64)
        )
        self._friend_state = self._bind(
            "SteamAPI_ISteamFriends_GetFriendPersonaState", c_int, (P, c_uint64)
        )
        self._set_presence = self._bind(
            "SteamAPI_ISteamFriends_SetRichPresence", c_bool, (P, c_char_p, c_char_p)
        )
        self._clear_presence = self._bind(
            "SteamAPI_ISteamFriends_ClearRichPresence", None, (P,)
        )
        self._reply_friend = self._bind(
            "SteamAPI_ISteamFriends_ReplyToFriendMessage", c_bool, (P, c_uint64, c_char_p)
        )
        self._get_friend_presence = self._bind(
            "SteamAPI_ISteamFriends_GetFriendRichPresence", c_char_p, (P, c_uint64, c_char_p)
        )
        self._request_friend_presence = self._bind(
            "SteamAPI_ISteamFriends_RequestFriendRichPresence", None, (P, c_uint64)
        )
        self._avatar_small = self._bind(
            "SteamAPI_ISteamFriends_GetSmallFriendAvatar", c_int, (P, c_uint64)
        )
        self._avatar_medium = self._bind(
            "SteamAPI_ISteamFriends_GetMediumFriendAvatar", c_int, (P, c_uint64)
        )
        self._image_size = self._bind(
            "SteamAPI_ISteamUtils_GetImageSize", c_bool,
            (P, c_int, POINTER(c_uint32), POINTER(c_uint32)),
        )
        self._image_rgba = self._bind(
            "SteamAPI_ISteamUtils_GetImageRGBA", c_bool,
            (P, c_int, POINTER(c_uint8), c_int),
        )

        self.my_steamid = int(self._get_steamid(self.user_iface))
        name = self._persona_name(self.friends_iface)
        self.my_name = name.decode("utf-8", "replace") if name else str(self.my_steamid)

        # Во время перезапуска SteamAPI_Init может успеть вернуть True, хотя клиент
        # уже выходит или ещё не вошёл в аккаунт. Такой сеанс сразу развалится.
        running = True
        if self._is_running_fn is not None:
            try:
                running = bool(self._is_running_fn())
            except Exception:
                running = False
        logged = True
        if self._logged_on is not None and self.user_iface:
            try:
                logged = bool(self._logged_on(self.user_iface))
            except Exception:
                logged = False
        if not running or not logged:
            self.shutdown()
            raise SteamError("Клиент Steam ещё не готов — жду завершения перезапуска…")

        # Колбэки статусов соединений
        self._cb_ref = CONN_STATUS_CB(self._on_conn_status)
        set_cb = self._bind(
            "SteamAPI_ISteamNetworkingUtils_SetGlobalCallback_SteamNetConnectionStatusChanged",
            None,
            (P, P),
        )
        if set_cb:
            set_cb(self.nutils, self._cb_ref)

        # Поднимаем лимит скорости отправки SteamNetworkingSockets (по умолчанию 256 КБ/с).
        self._set_config_value = self._bind(
            "SteamAPI_ISteamNetworkingUtils_SetConfigValue",
            c_bool,
            (P, c_int, c_int, c_void_p, c_int, c_void_p),
        )
        if self._set_config_value:
            rate = c_int32(STEAM_SEND_RATE)
            for key in (NET_CONFIG_SEND_RATE_MIN, NET_CONFIG_SEND_RATE_MAX):
                try:
                    self._set_config_value(
                        self.nutils, key, NET_CONFIG_GLOBAL, None,
                        NET_CONFIG_INT32, byref(rate),
                    )
                except Exception:
                    pass

        init_relay = self._bind("SteamAPI_ISteamNetworkingUtils_InitRelayNetworkAccess", None, (P,))
        if init_relay:
            init_relay(self.nutils)
        self._relay_status_fn = self._bind(
            "SteamAPI_ISteamNetworkingUtils_GetRelayNetworkStatus", c_int, (P, P)
        )

        self.connected = True
        return True

    def shutdown(self) -> None:
        if not self.dll:
            return
        for conn in list(self._conns):
            try:
                self.close(conn, linger=False)
            except Exception:
                pass
        for handle in list(self._listens):
            try:
                self._release_listen(self.sns, handle)
            except Exception:
                pass
        self._listens.clear()
        self._conns.clear()
        self._accepted.clear()
        self._closed.clear()
        self._outgoing.clear()
        try:
            while True:
                self._events.get_nowait()
        except Exception:
            pass
        if self._initialized and self._shutdown_fn:
            try:
                self._shutdown_fn()
            except Exception:
                pass
        self._initialized = False
        self.connected = False
        handle = self._dll_dir_handle
        self._dll_dir_handle = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    def is_steam_running(self) -> bool:
        """Запущен ли клиент Steam (ложно после его перезапуска/выхода)."""
        if not self.connected:
            return False
        if self._is_running_fn is not None:
            try:
                if not self._is_running_fn():
                    return False
            except Exception:
                return False
        if self._logged_on is not None and self.user_iface:
            try:
                if not self._logged_on(self.user_iface):
                    return False
            except Exception:
                return False
        return True

    # --------------------------------------------------------------- колбэки
    def _on_conn_status(self, pinfo) -> None:
        if not pinfo:
            return
        try:
            self._events.put(string_at(pinfo, 224))
        except Exception:
            pass

    def poll(self) -> None:
        """Крутим колбэки Steam и разбираем накопившиеся события."""
        if not self.connected:
            return
        if self._run_callbacks:
            self._run_callbacks()
        if self._sns_run_callbacks:
            self._sns_run_callbacks(self.sns)
        while True:
            try:
                raw = self._events.get_nowait()
            except Empty:
                break
            self._ingest(raw)

    def _ingest(self, raw: bytes) -> None:
        hconn = int.from_bytes(raw[0:4], "little")
        info = raw[_CB_HEADER:]
        state = int.from_bytes(info[_OFF_STATE:_OFF_STATE + 4], "little", signed=True)
        end = int.from_bytes(info[_OFF_END:_OFF_END + 4], "little", signed=True)
        peer = int.from_bytes(info[_OFF_PEER:_OFF_PEER + 8], "little")
        listen = int.from_bytes(info[_OFF_LISTEN:_OFF_LISTEN + 4], "little")

        rec = self._conns.get(hconn)
        if rec is None:
            incoming = listen != INVALID_SOCKET and hconn not in self._outgoing
            rec = {"state": state, "peer": peer, "incoming": incoming, "accepted": False,
                   "end": 0, "listen": listen}
            self._conns[hconn] = rec
        rec["state"] = state
        rec["listen"] = listen
        if peer:
            rec["peer"] = peer
        if end:
            rec["end"] = end

        if rec["incoming"] and not rec["accepted"] and state in (CONN_CONNECTING, CONN_CONNECTED):
            if self._accept(self.sns, hconn) == 1:
                rec["accepted"] = True
                self._accepted.append((hconn, rec["peer"]))

        if state in TERMINAL_STATES:
            # Принятое соединение не выбрасываем сразу: движок должен успеть
            # дочитать последние сообщения (kicked / lobby_closed / error),
            # а запись освободит SteamNet.close(). Непринятые входящие
            # (их никто не слушает) убираем сразу, чтобы не копились.
            if rec["accepted"] and not rec.get("closed_reported"):
                rec["closed_reported"] = True
                self._closed.append((hconn, rec["end"]))
            elif not rec["accepted"]:
                self._conns.pop(hconn, None)

    def take_accepted(self) -> list[tuple[int, int]]:
        out, self._accepted = self._accepted, []
        return out

    def take_closed(self) -> list[tuple[int, int]]:
        out, self._closed = self._closed, []
        return out

    # ------------------------------------------------------------- соединения
    def listen_p2p(self, virtual_port: int = 0) -> int:
        handle = self._create_listen_p2p(self.sns, int(virtual_port), 0, None)
        if handle == INVALID_SOCKET:
            raise SteamError("Не удалось открыть P2P listen-сокет (виртуальный порт занят?)")
        self._listens.add(handle)
        return handle

    def listen_ip(self, host: str, port: int) -> int:
        addr = IPv4Addr.for_host(host, port)
        handle = self._create_listen_ip(self.sns, byref(addr), 0, None)
        if handle == INVALID_SOCKET:
            raise SteamError(f"Не удалось слушать {host}:{port} (порт занят?)")
        self._listens.add(handle)
        return handle

    def release_listen(self, handle: int) -> None:
        try:
            self._release_listen(self.sns, handle)
        finally:
            self._listens.discard(handle)

    def connect_p2p(self, steamid: int, virtual_port: int = 0) -> int:
        ident = SteamNetworkingIdentity.for_steamid(steamid)
        conn = self._connect_p2p(self.sns, byref(ident), int(virtual_port), 0, None)
        if conn in (INVALID_CONN, 0):
            raise SteamError("Steam отказал в P2P-соединении (неверный SteamID?)")
        self._outgoing.add(conn)
        self._conns[conn] = {
            "state": CONN_CONNECTING,
            "peer": int(steamid),
            "incoming": False,
            "accepted": True,
            "end": 0,
        }
        return conn

    def connect_ip(self, host: str, port: int) -> int:
        addr = IPv4Addr.for_host(host, port)
        conn = self._connect_ip(self.sns, byref(addr), 0, None)
        if conn in (INVALID_CONN, 0):
            raise SteamError(f"Не удалось подключиться к {host}:{port}")
        self._outgoing.add(conn)
        self._conns[conn] = {
            "state": CONN_CONNECTING,
            "peer": 0,
            "incoming": False,
            "accepted": True,
            "end": 0,
        }
        return conn

    def state(self, conn: int) -> int:
        rec = self._conns.get(conn)
        return CONN_INVALID if rec is None else int(rec["state"])

    def peer(self, conn: int) -> int:
        rec = self._conns.get(conn) or {}
        return int(rec.get("peer") or 0)

    def listen_of(self, conn: int) -> int:
        rec = self._conns.get(conn) or {}
        return int(rec.get("listen") or 0)

    def send(self, conn: int, data: bytes, flags: int = SEND_RELIABLE) -> int:
        out = c_uint64()
        return int(self._send_fn(self.sns, conn, data, len(data), flags, byref(out)))

    def receive(self, conn: int) -> list[bytes] | None:
        count = self._recv_fn(self.sns, conn, self._msg_buf, 64)
        if count < 0:
            return None
        messages: list[bytes] = []
        for i in range(count):
            msg = self._msg_buf[i]
            if not msg:
                continue
            try:
                data_ptr = c_void_p.from_address(msg).value
                size = c_int.from_address(msg + 8).value
                if data_ptr and size > 0:
                    messages.append(string_at(data_ptr, size))
            finally:
                if self._msg_release:
                    self._msg_release(msg)
        return messages

    def pending_reliable(self, conn: int) -> int:
        """Сколько байт ещё висит в очереди на отправку (для backpressure)."""
        buf = create_string_buffer(512)
        try:
            if self._realtime_status_fn and self._realtime_status_fn(self.sns, conn, buf, None, 0):
                return int.from_bytes(buf.raw[40:44], "little")
            if self._quick_status_fn and self._quick_status_fn(self.sns, conn, buf):
                return int.from_bytes(buf.raw[40:44], "little")
        except Exception:
            pass
        return 0

    def close(self, conn: int, linger: bool = True) -> None:
        try:
            self._close_conn(self.sns, conn, 0, b"sidelane", linger)
        except Exception:
            pass
        self._conns.pop(conn, None)

    # ------------------------------------------------------------------ прочее
    def set_presence(self, value: str, key: str = "sidelane") -> bool:
        """Rich presence виден друзьям, если у них тот же appid (у нас 480)."""
        if not self.connected or not self._set_presence:
            return False
        try:
            return bool(self._set_presence(self.friends_iface, key.encode("utf-8"),
                                          value.encode("utf-8")))
        except Exception:
            return False

    def clear_presence(self) -> None:
        if self.connected and self._clear_presence:
            try:
                self._clear_presence(self.friends_iface)
            except Exception:
                pass

    def send_friend_message(self, steamid: int, text: str) -> bool:
        """Отправить сообщение другу в чат Steam (если возможно)."""
        if not self.connected or not self._reply_friend or not steamid or not text:
            return False
        try:
            return bool(self._reply_friend(self.friends_iface, int(steamid),
                                           str(text).encode("utf-8")))
        except Exception:
            return False

    def request_friend_presence(self, steamid: int) -> None:
        if self.connected and self._request_friend_presence:
            try:
                self._request_friend_presence(self.friends_iface, int(steamid))
            except Exception:
                pass

    def friend_presence(self, steamid: int, key: str = "sidelane") -> str:
        if not self.connected or not self._get_friend_presence:
            return ""
        try:
            raw = self._get_friend_presence(self.friends_iface, int(steamid),
                                            key.encode("utf-8"))
            return raw.decode("utf-8", "replace") if raw else ""
        except Exception:
            return ""

    def friend_avatar(self, steamid: int) -> tuple[int, int, bytes] | None:
        """Аватар из Steam (medium 64x64, иначе small 32x32) как RGBA-пиксели."""
        if not self.connected:
            return None
        try:
            handle = 0
            if self._avatar_medium:
                handle = int(self._avatar_medium(self.friends_iface, int(steamid)))
            if handle <= 0 and self._avatar_small:
                handle = int(self._avatar_small(self.friends_iface, int(steamid)))
            if handle <= 0 or not self._image_size or not self._image_rgba:
                return None
            width, height = c_uint32(0), c_uint32(0)
            if not self._image_size(self.utils_iface, handle, byref(width), byref(height)):
                return None
            w, h = int(width.value), int(height.value)
            if not (0 < w <= 256 and 0 < h <= 256):
                return None
            size = w * h * 4
            buf = (c_uint8 * size)()
            if not self._image_rgba(self.utils_iface, handle, buf, size):
                return None
            return w, h, bytes(buf)
        except Exception:
            return None

    def relay_status(self) -> int:
        # SteamRelayNetworkStatus_t — 272 байта, с запасом
        buf = create_string_buffer(512)
        try:
            if self._relay_status_fn:
                return int(self._relay_status_fn(self.nutils, buf))
        except Exception:
            pass
        return 0

    def friends(self) -> list[dict]:
        if not self.connected:
            return []
        count = self._friend_count(self.friends_iface, FRIEND_FLAG_IMMEDIATE)
        result = []
        for i in range(max(0, count)):
            sid = int(self._friend_by_index(self.friends_iface, i, FRIEND_FLAG_IMMEDIATE))
            raw = self._friend_name(self.friends_iface, sid)
            name = raw.decode("utf-8", "replace") if raw else str(sid)
            state = int(self._friend_state(self.friends_iface, sid))
            self._friend_names[sid] = name
            result.append({"id": sid, "name": name, "state": state})
        result.sort(key=lambda f: (f["state"] == 0, f["name"].lower()))
        return result

    def name_of(self, steamid: int) -> str:
        if not steamid:
            return "?"
        if steamid == self.my_steamid:
            return self.my_name + " (вы)"
        if steamid in self._friend_names:
            return self._friend_names[steamid]
        if self.connected and self._friend_name:
            try:
                raw = self._friend_name(self.friends_iface, steamid)
                if raw:
                    name = raw.decode("utf-8", "replace")
                    self._friend_names[steamid] = name
                    return name
            except Exception:
                pass
        return str(steamid)

    def is_friend(self, steamid: int) -> bool:
        if not steamid:
            return False
        if steamid == self.my_steamid:
            return True
        try:
            count = self._friend_count(self.friends_iface, FRIEND_FLAG_IMMEDIATE)
            for i in range(max(0, count)):
                if int(self._friend_by_index(self.friends_iface, i, FRIEND_FLAG_IMMEDIATE)) == steamid:
                    return True
        except Exception:
            pass
        return False

    def wait_relay(self, timeout: float = 8.0) -> int:
        """Ждём готовности relay-сети Steam (100 == Current)."""
        deadline = time.monotonic() + timeout
        status = self.relay_status()
        while status != 100 and time.monotonic() < deadline:
            self.poll()
            time.sleep(0.1)
            status = self.relay_status()
        return status
