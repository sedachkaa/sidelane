#!/usr/bin/env python3
"""Точка входа Sidelane.

Запуск:
    python main.py            # окно
    python main.py host --port 25565
    python main.py join --friend 7656119... --port 25565
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
os.chdir(ROOT)  # steam_appid.txt и steam_api64.dll ищутся относительно рабочего каталога
sys.path.insert(0, str(ROOT))

if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

from sidelane.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
