"""Мелочи: конфиг в JSON рядом с приложением."""

from __future__ import annotations

import json
import sys
from pathlib import Path

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) \
    else Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "sidelane.json"

DEFAULTS = {
    "mode": "host",
    "proto": "tcp",
    "port": 25565,
    "local_port": 25565,
    "virtual_port": 0,
    "friends_only": True,
    "appid": 480,
    "last_friend": "",
}


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update({k: v for k, v in raw.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return data


def save(data: dict) -> None:
    try:
        merged = dict(DEFAULTS)
        merged.update({k: v for k, v in data.items() if k in DEFAULTS})
        CONFIG_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
