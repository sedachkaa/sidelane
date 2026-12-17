"""Рисует иконку build/sidelane.ico без внешних картинок (нужен Pillow).

Мотив Sidelane: тёмная плитка, «туннель» из двух вложенных рамок и огонёк в центре.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "build" / "sidelane.ico"
SIZE = 256
SCALE = 4


def draw() -> Image.Image:
    size = SIZE * SCALE
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # внешняя плитка
    pad = int(size * 0.035)
    radius = int(size * 0.24)
    d.rounded_rectangle((pad, pad, size - pad, size - pad), radius=radius,
                        fill=(12, 20, 34, 255), outline=(38, 58, 92, 255),
                        width=max(2, size // 96))

    # внешняя рамка-туннель
    o_pad = int(size * 0.16)
    o_rad = int(size * 0.15)
    o_w = max(8, int(size * 0.045))
    d.rounded_rectangle((o_pad, o_pad, size - o_pad, size - o_pad), radius=o_rad,
                        fill=(20, 36, 63, 255), outline=(76, 130, 247, 255), width=o_w)

    # внутренняя рамка
    i_pad = int(size * 0.28)
    i_rad = int(size * 0.085)
    i_w = max(5, int(size * 0.026))
    d.rounded_rectangle((i_pad, i_pad, size - i_pad, size - i_pad), radius=i_rad,
                        fill=(15, 27, 48, 255), outline=(63, 111, 201, 255), width=i_w)

    # огонёк в центре
    c = size / 2
    r = size * 0.075
    glow_r = size * 0.115
    d.ellipse((c - glow_r, c - glow_r, c + glow_r, c + glow_r),
              fill=(40, 74, 140, 255))
    d.ellipse((c - r, c - r, c + r, c + r), fill=(157, 188, 255, 255))
    core = size * 0.035
    d.ellipse((c - core, c - core, c + core, c + core), fill=(233, 240, 255, 255))

    return img.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image = draw()
    image.save(OUT, format="ICO",
               sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                      (128, 128), (256, 256)])
    print(f"icon: {OUT} ({OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
