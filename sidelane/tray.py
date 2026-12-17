"""Значок Sidelane в системном трее Windows (pystray + Pillow).

Используется только для сворачивания окна при закрытии: окно прячется,
приложение продолжает работать и остаётся в сети Steam. Выход — через
пункт «Выйти» в меню значка.
"""

from __future__ import annotations

import threading
from pathlib import Path


def _load_icon_image(icon_path: str | None):
    from PIL import Image, ImageDraw

    if icon_path:
        try:
            path = Path(icon_path)
            if path.is_file():
                return Image.open(path).convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=(20, 36, 63, 255),
                           outline=(76, 130, 247, 255), width=4)
    draw.rounded_rectangle((18, 18, 46, 46), radius=7, fill=(76, 130, 247, 255))
    return img


class TrayIcon:
    def __init__(self, icon_path: str | None, on_open, on_exit) -> None:
        import pystray

        image = _load_icon_image(icon_path)
        menu = pystray.Menu(
            pystray.MenuItem("Открыть Sidelane", lambda _icon, _item: on_open(),
                             default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выйти", lambda _icon, _item: on_exit()),
        )
        self._icon = pystray.Icon("sidelane", image, "Sidelane", menu)
        self._thread = threading.Thread(target=self._run, name="sidelane-tray",
                                        daemon=True)

    def _run(self) -> None:
        try:
            self._icon.run()
        except Exception:
            pass

    def start(self) -> None:
        self._thread.start()

    def notify(self, message: str, title: str = "Sidelane") -> None:
        try:
            self._icon.notify(message, title)
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:
            pass
