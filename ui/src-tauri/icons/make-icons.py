"""Генерация иконок Lyci без внешних ассетов.

Палитра: #071719, #10282B, #55E5D0, #E5F1EF.
Запуск: python ui/src-tauri/icons/make-icons.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
SIZE = 512
BG = (7, 23, 25, 255)
BG_2 = (16, 40, 43, 255)
ACCENT = (85, 229, 208, 255)
INK = (229, 241, 239, 255)


def radial_background() -> Image.Image:
    image = Image.new("RGBA", (SIZE, SIZE), BG)
    pixels = image.load()
    for y in range(SIZE):
        for x in range(SIZE):
            dx = (x - SIZE * 0.5) / (SIZE * 0.5)
            dy = (y - SIZE * 0.42) / (SIZE * 0.5)
            distance = min(1.0, math.sqrt(dx * dx + dy * dy))
            blend = (1.0 - distance) ** 1.8
            pixels[x, y] = tuple(
                int(BG[index] + (BG_2[index] - BG[index]) * blend) for index in range(3)
            ) + (255,)
    return image


def rounded_mask(radius: int) -> Image.Image:
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, SIZE - 1, SIZE - 1), radius=radius, fill=255)
    return mask


def sparkle(draw: ImageDraw.ImageDraw, cx: float, cy: float, radius: float, fill) -> None:
    """Четырёхлучевая звезда с вогнутыми лучами."""
    points = []
    for index in range(8):
        angle = math.radians(index * 45 - 90)
        length = radius if index % 2 == 0 else radius * 0.24
        points.append((cx + math.cos(angle) * length, cy + math.sin(angle) * length))
    draw.polygon(points, fill=fill)


def build() -> Image.Image:
    image = radial_background()

    glow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        (SIZE * 0.18, SIZE * 0.18, SIZE * 0.82, SIZE * 0.82),
        fill=(85, 229, 208, 120),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(58))
    image = Image.alpha_composite(image, glow)

    draw = ImageDraw.Draw(image)
    ring = (SIZE * 0.155, SIZE * 0.155, SIZE * 0.845, SIZE * 0.845)
    draw.ellipse(ring, outline=(85, 229, 208, 90), width=6)
    draw.ellipse(
        (SIZE * 0.205, SIZE * 0.205, SIZE * 0.795, SIZE * 0.795),
        outline=(229, 241, 239, 34),
        width=3,
    )

    sparkle(draw, SIZE * 0.5, SIZE * 0.5, SIZE * 0.29, ACCENT)
    sparkle(draw, SIZE * 0.68, SIZE * 0.32, SIZE * 0.1, INK)
    sparkle(draw, SIZE * 0.32, SIZE * 0.68, SIZE * 0.07, (229, 241, 239, 170))

    image.putalpha(rounded_mask(int(SIZE * 0.22)))
    return image


def main() -> None:
    icon = build()
    icon.save(HERE / "icon.png")
    icon.resize((256, 256), Image.LANCZOS).save(HERE / "128x128@2x.png")
    icon.resize((128, 128), Image.LANCZOS).save(HERE / "128x128.png")
    icon.resize((32, 32), Image.LANCZOS).save(HERE / "32x32.png")
    icon.save(
        HERE / "icon.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print("Иконки записаны в", HERE)


if __name__ == "__main__":
    main()
