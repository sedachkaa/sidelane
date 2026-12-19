"""Защита от запуска второго экземпляра Sidelane.

Первый экземпляр держит именованный мьютекс Windows и слушает localhost-порт,
через который второй экземпляр просит показать уже открытое окно (в том числе
из трея). На не-Windows используется блокировка файла.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path


def state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "Sidelane"
    return Path.home() / ".sidelane"


class SingleInstance:
    def __init__(self, name: str = "Sidelane", directory: Path | None = None) -> None:
        self.name = name
        self.on_show = None
        self._dir = Path(directory) if directory is not None else state_dir()
        self._port_file = self._dir / "instance.port"
        self._mutex = None
        self._lock_file = None
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._owns = False
        self._port = 0

    # ------------------------------------------------------------------ захват
    def acquire(self) -> bool:
        if sys.platform == "win32":
            return self._acquire_windows()
        return self._acquire_posix()

    def _acquire_windows(self) -> bool:
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            handle = k32.CreateMutexW(None, False, f"Local\\{self.name}.SingleInstance")
            err = ctypes.get_last_error()
            if not handle:
                # Не смогли создать мьютекс — не мешаем запуску.
                self._owns = True
                return True
            if err == 183:  # ERROR_ALREADY_EXISTS
                k32.CloseHandle(handle)
                self._owns = False
                return False
            self._mutex = handle
            self._k32 = k32
            self._owns = True
            return True
        except Exception:
            self._owns = True
            return True

    def _acquire_posix(self) -> bool:
        try:
            import fcntl

            self._dir.mkdir(parents=True, exist_ok=True)
            fh = open(self._dir / "instance.lock", "a+")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                self._owns = False
                return False
            self._lock_file = fh
            self._owns = True
            return True
        except Exception:
            self._owns = True
            return True

    # ------------------------------------------------------------------ сервер
    def start_server(self) -> None:
        if not self._owns or self._server is not None:
            return
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            srv.settimeout(0.3)
        except OSError:
            try:
                srv.close()
            except Exception:
                pass
            return
        self._server = srv
        self._port = int(srv.getsockname()[1])
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._port_file.write_text(f"{self._port}\n{os.getpid()}\n", encoding="ascii")
        except OSError:
            pass
        self._thread = threading.Thread(target=self._serve, name="sidelane-single",
                                        daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            srv = self._server
            if srv is None:
                return
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                conn.settimeout(0.5)
                data = conn.recv(64)
                if data.strip() == b"show":
                    cb = self.on_show
                    if cb is not None:
                        try:
                            cb()
                        except Exception:
                            pass
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    # ------------------------------------------------------------- второй запуск
    def signal_existing(self, timeout: float = 1.5) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            port = self._read_port()
            if port:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.35) as sock:
                        sock.sendall(b"show\n")
                    return True
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.08)

    def _read_port(self) -> int:
        try:
            text = self._port_file.read_text(encoding="ascii")
            first = text.splitlines()[0].strip()
            port = int(first)
            if 0 < port < 65536:
                return port
        except (OSError, ValueError, IndexError):
            pass
        return 0

    # ------------------------------------------------------------------ выпуск
    def release(self) -> None:
        self._stop.set()
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if self._port:
            try:
                lines = self._port_file.read_text(encoding="ascii").splitlines()
                if lines and lines[0].strip() == str(self._port):
                    self._port_file.unlink()
            except OSError:
                pass
            self._port = 0
        if self._lock_file is not None:
            try:
                self._lock_file.close()
            except OSError:
                pass
            self._lock_file = None
        if self._mutex is not None:
            try:
                self._k32.CloseHandle(self._mutex)
            except Exception:
                pass
            self._mutex = None
        self._owns = False


def show_already_running_message() -> None:
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, "Sidelane уже запущен.", "Sidelane", 0x40
            )
            return
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("Sidelane", "Sidelane уже запущен.", parent=root)
        root.destroy()
    except Exception:
        pass
