"""Добавление Sidelane в библиотеку Steam как «сторонней игры».

Steam не умеет добавлять ярлыки через реестр — только через бинарный файл
`userdata/<accountid>/config/shortcuts.vdf`. Здесь маленький парсер/писатель
этого формата (KeyValues binary) и аккуратное добавление/удаление записи.

Файл трогаем только если он успешно разобрался; перед записью делаем .bak.
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

IS_WINDOWS = sys.platform.startswith("win")

TOK_OBJECT = 0x00
TOK_STRING = 0x01
TOK_INT32 = 0x02
TOK_FLOAT32 = 0x03
TOK_POINTER = 0x04
TOK_WSTRING = 0x05
TOK_COLOR = 0x06
TOK_UINT64 = 0x07
TOK_END = 0x08

SHORTCUT_NAME = "Sidelane"
LEGACY_NAMES = ("portholeksd", "porthole")


class VDFError(ValueError):
    pass


# ------------------------------------------------------------------ binary VDF
def _read_cstr(data: bytes, pos: int) -> tuple[str, int]:
    end = data.find(b"\x00", pos)
    if end < 0:
        raise VDFError("обрезанная строка")
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _read_wstr(data: bytes, pos: int) -> tuple[str, int]:
    end = pos
    while end + 1 < len(data) and data[end:end + 2] != b"\x00\x00":
        end += 2
    if end + 1 >= len(data):
        raise VDFError("обрезанная широкая строка")
    return data[pos:end].decode("utf-16-le", "replace"), end + 2


def _parse_object(data: bytes, pos: int) -> tuple[dict, int]:
    obj: dict = {}
    while True:
        if pos >= len(data):
            raise VDFError("неожиданный конец файла")
        token = data[pos]
        pos += 1
        if token == TOK_END:
            return obj, pos
        name, pos = _read_cstr(data, pos)
        if token == TOK_OBJECT:
            value, pos = _parse_object(data, pos)
        elif token == TOK_STRING:
            value, pos = _read_cstr(data, pos)
        elif token in (TOK_INT32, TOK_POINTER, TOK_COLOR):
            value = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif token == TOK_FLOAT32:
            value = struct.unpack_from("<f", data, pos)[0]
            pos += 4
        elif token == TOK_UINT64:
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        elif token == TOK_WSTRING:
            value, pos = _read_wstr(data, pos)
        else:
            raise VDFError(f"неизвестный тип {token:#x} в ключе {name!r}")
        obj[name] = value


def parse_vdf(data: bytes) -> tuple[str, dict]:
    if not data or data[0] != TOK_OBJECT:
        raise VDFError("это не бинарный VDF")
    root_name, pos = _read_cstr(data, 1)
    root, _ = _parse_object(data, pos)
    return root_name, root


def _write_object(obj: dict) -> bytes:
    out = bytearray()
    for key, value in obj.items():
        if isinstance(value, dict):
            out += bytes((TOK_OBJECT,)) + key.encode("utf-8") + b"\x00"
            out += _write_object(value)
        elif isinstance(value, str):
            out += bytes((TOK_STRING,)) + key.encode("utf-8") + b"\x00"
            out += value.encode("utf-8") + b"\x00"
        elif isinstance(value, bool):
            out += bytes((TOK_INT32,)) + key.encode("utf-8") + b"\x00"
            out += struct.pack("<i", int(value))
        elif isinstance(value, int):
            out += bytes((TOK_INT32,)) + key.encode("utf-8") + b"\x00"
            out += struct.pack("<i", value)
        elif isinstance(value, float):
            out += bytes((TOK_FLOAT32,)) + key.encode("utf-8") + b"\x00"
            out += struct.pack("<f", value)
        else:
            raise VDFError(f"не умею писать {key!r} типа {type(value).__name__}")
    out += bytes((TOK_END,))
    return bytes(out)


def dump_vdf(root_name: str, root: dict) -> bytes:
    # Steam пишет 0x08 и после корневого объекта: пустой shortcuts.vdf — 13 байт
    # (00 "shortcuts" 00 08 08). Без завершающего 0x08 Steam не загружает файл.
    return (bytes((TOK_OBJECT,)) + root_name.encode("utf-8") + b"\x00"
            + _write_object(root) + bytes((TOK_END,)))


# ------------------------------------------------------------------ Steam paths
def steam_path() -> Path | None:
    if IS_WINDOWS:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                raw = winreg.QueryValueEx(key, "SteamPath")[0]
            path = Path(raw)
            if path.is_dir():
                return path
        except Exception:
            pass
        for guess in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
            if Path(guess).is_dir():
                return Path(guess)
        return None
    for guess in (Path.home() / ".steam/steam", Path.home() / ".local/share/Steam"):
        if guess.is_dir():
            return guess
    return None


def _account_ids(steam: Path) -> list[str]:
    """SteamID64 из loginusers.vdf -> accountid (младшие 32 бита), сначала основной."""
    found: list[tuple[int, int, str]] = []
    try:
        text = (steam / "config" / "loginusers.vdf").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    for match in re.finditer(r'"(7656119\d{10})"\s*\{(.*?)\}', text, re.S):
        steamid = int(match.group(1))
        body = match.group(2)
        recent = re.search(r'"MostRecent"\s*"1"', body) is not None
        stamp = re.search(r'"timestamp"\s*"(\d+)"', body)
        found.append((1 if recent else 0, int(stamp.group(1)) if stamp else 0,
                      str(steamid & 0xFFFFFFFF)))
    found.sort(reverse=True)
    ids = [item[2] for item in found]
    try:
        for entry in sorted((steam / "userdata").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if entry.is_dir() and entry.name.isdigit() and entry.name not in ids:
                ids.append(entry.name)
    except OSError:
        pass
    return ids


def shortcuts_path(steam: Path | None = None) -> Path | None:
    steam = steam or steam_path()
    if steam is None:
        return None
    ids = _account_ids(steam)
    if not ids:
        return None
    base = steam / "userdata" / ids[0] / "config"
    return base / "shortcuts.vdf"


def steam_running() -> bool:
    if not IS_WINDOWS:
        try:
            out = subprocess.run(["pgrep", "-x", "steam"], capture_output=True, text=True)
            return bool(out.stdout.strip())
        except OSError:
            return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq steam.exe", "/NH"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "steam.exe" in out.stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return False


def _app_id(exe: str, name: str) -> int:
    """Steam считает AppID ярлыка как crc32(exe + name) | 0x80000000."""
    crc = zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF
    value = crc | 0x80000000
    return value - 0x100000000 if value >= 0x80000000 else value


def _entry(index: int, name: str, exe: Path, start_dir: Path,
           launch_options: str = "", tags: tuple[str, ...] = ("Sidelane",)) -> dict:
    exe_str = str(exe)
    return {
        "appid": _app_id(exe_str, name),
        "AppName": name,
        "Exe": f'"{exe_str}"',
        "StartDir": f'"{str(start_dir)}"',
        "icon": exe_str,
        "ShortcutPath": "",
        "LaunchOptions": launch_options,
        "IsHidden": 0,
        "AllowDesktopConfig": 1,
        "AllowOverlay": 1,
        "OpenVR": 0,
        "Devkit": 0,
        "DevkitGameID": "",
        "DevkitOverrideAppID": 0,
        "LastPlayTime": 0,
        "FlatpakAppID": "",
        "tags": {str(i): tag for i, tag in enumerate(tags)},
    }


def app_target() -> tuple[Path, Path, str]:
    """Что прописать в ярлык: (exe, start_dir, launch_options)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return exe, exe.parent, ""
    root = Path(__file__).resolve().parent.parent
    bat = root / "Sidelane.bat"
    if bat.is_file():
        return bat, root, ""
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = pythonw if pythonw.is_file() else python
    return exe, root, f'"{root / "main.py"}" gui'


def _read_shortcuts(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = path.read_bytes()
    root_name, root = parse_vdf(data)
    if root_name != "shortcuts":
        raise VDFError(f"неожиданный корень файла: {root_name}")
    return root


def _write_shortcuts(path: Path, root: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        backup = path.with_suffix(path.suffix + ".sidelane.bak")
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass
    # подчищаем резервные копии прежнего имени
    for legacy in (".porthole.bak", ".portholeksd.bak"):
        try:
            path.with_suffix(path.suffix + legacy).unlink()
        except OSError:
            pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(dump_vdf("shortcuts", root))
    os.replace(tmp, path)


def _next_index(root: dict) -> str:
    numbers = [int(k) for k in root if str(k).isdigit()]
    return str(max(numbers) + 1 if numbers else 0)


def add_shortcut(name: str = SHORTCUT_NAME, steam_dir: Path | None = None) -> tuple[bool, str]:
    steam = steam_dir or steam_path()
    if steam is None:
        return False, "Не нашёл установленный Steam (реестр HKCU\\Software\\Valve\\Steam пуст)."
    path = shortcuts_path(steam)
    if path is None:
        return False, "Не нашёл папку userdata в Steam. Запустите Steam и войдите в аккаунт."
    exe, start_dir, options = app_target()
    try:
        root = _read_shortcuts(path)
    except (VDFError, OSError) as exc:
        return False, f"Не смог прочитать shortcuts.vdf: {exc}"

    def matches(item: object) -> bool:
        if not isinstance(item, dict):
            return False
        app = str(item.get("AppName", "")).lower()
        return app == name.lower() or app in LEGACY_NAMES

    for key, item in root.items():
        if matches(item):
            item.update(_entry(0, name, exe, start_dir, options))
            try:
                _write_shortcuts(path, root)
            except OSError as exc:
                return False, f"Не смог записать shortcuts.vdf: {exc}"
            return True, ("Ярлык Sidelane обновлён в библиотеке Steam. "
                          "Если Steam был открыт — полностью перезапустите его.")
    root[_next_index(root)] = _entry(0, name, exe, start_dir, options)
    try:
        _write_shortcuts(path, root)
    except OSError as exc:
        return False, f"Не смог записать shortcuts.vdf: {exc}"
    note = ("Ярлык добавлен в библиотеку Steam. Если Steam сейчас открыт, "
            "полностью закройте и откройте его снова — иначе он может перезаписать список.")
    return True, note


def remove_shortcut(name: str = SHORTCUT_NAME, steam_dir: Path | None = None) -> tuple[bool, str]:
    steam = steam_dir or steam_path()
    if steam is None:
        return False, "Не нашёл Steam."
    path = shortcuts_path(steam)
    if path is None or not path.is_file():
        return True, "Ярлыка и так нет."
    try:
        root = _read_shortcuts(path)
    except (VDFError, OSError) as exc:
        return False, f"Не смог прочитать shortcuts.vdf: {exc}"
    keep = {k: v for k, v in root.items()
            if not (isinstance(v, dict)
                    and (str(v.get("AppName", "")).lower() == name.lower()
                         or str(v.get("AppName", "")).lower() in LEGACY_NAMES))}
    if len(keep) == len(root):
        return True, "Ярлык Sidelane не найден — ничего не менял."
    renumbered = {str(i): value for i, value in enumerate(keep.values())}
    try:
        _write_shortcuts(path, renumbered)
    except OSError as exc:
        return False, f"Не смог записать shortcuts.vdf: {exc}"
    return True, "Ярлык удалён из библиотеки Steam (перезапустите Steam)."


# ------------------------------------------------------------------ перезапуск
def restart_steam(add: bool = True, remove: bool = False) -> tuple[bool, str]:
    """Закрыть Steam, записать ярлык, запустить Steam снова."""
    steam = steam_path()
    if steam is None:
        return False, "Не нашёл Steam."
    exe = steam / "steam.exe"
    was_running = steam_running()
    if was_running:
        try:
            subprocess.Popen([str(exe), "-shutdown"], close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            return False, f"Не смог закрыть Steam: {exc}"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and steam_running():
            time.sleep(0.4)
        if steam_running():
            return False, "Steam не закрылся за 30 секунд — закройте его вручную и повторите."

    ok = False
    message = ""
    try:
        if remove:
            ok, message = remove_shortcut()
        else:
            ok, message = add_shortcut()
    finally:
        # Steam нужно вернуть, даже если записать ярлык не удалось.
        if was_running:
            try:
                subprocess.Popen([str(exe)], close_fds=True)
            except OSError:
                pass

    if ok and was_running:
        message += " Steam перезапущен."
    return ok, message


def main(argv: list[str] | None = None) -> int:
    """CLI для установщика: --add / --remove / --restart-add / --restart-remove."""
    args = list(sys.argv[1:] if argv is None else argv)
    quiet = "--quiet" in args
    if "--remove" in args:
        ok, message = remove_shortcut()
    elif "--restart-remove" in args:
        ok, message = restart_steam(remove=True)
    elif "--restart-add" in args:
        ok, message = restart_steam(add=True)
    else:
        ok, message = add_shortcut()
    if not quiet:
        try:
            if sys.stdout:
                print(("OK: " if ok else "ОШИБКА: ") + message, flush=True)
        except Exception:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
