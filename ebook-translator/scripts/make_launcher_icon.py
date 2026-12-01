"""Generate assets/app.ico for the launcher exe.

Pure geometry, no font dependency, so it builds on any Windows machine.
Run: .venv/Scripts/python.exe scripts/make_launcher_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "app.ico"


def build(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 256.0

    def box(x0, y0, x1, y1):
        return (x0 * s, y0 * s, x1 * s, y1 * s)

    def poly(points):
        return [(x * s, y * s) for x, y in points]

    d.rounded_rectangle(box(8, 8, 248, 248), radius=54 * s, fill=(23, 78, 148, 255))
    d.rounded_rectangle(box(8, 8, 248, 248), radius=54 * s, outline=(120, 170, 225, 255), width=max(1, int(3 * s)))

    # open book: left page (source) and right page (translation)
    d.polygon(poly([(34, 76), (120, 90), (120, 198), (34, 184)]), fill=(255, 255, 255, 246))
    d.polygon(poly([(136, 90), (222, 76), (222, 184), (136, 198)]), fill=(233, 242, 252, 255))
    d.polygon(poly([(120, 90), (128, 84), (136, 90), (136, 198), (128, 204), (120, 198)]),
              fill=(160, 188, 220, 255))

    # Latin text lines on the left page
    for y, w in ((110, 62), (132, 52), (154, 58)):
        d.rounded_rectangle(box(50, y, 50 + w, y + 7), radius=3 * s, fill=(96, 128, 172, 255))

    # Hanzi-like blocks on the right page
    for row, yy in enumerate((110, 136, 162)):
        for col, xx in enumerate((152, 178)):
            d.rounded_rectangle(box(xx, yy, xx + 18, yy + 16), radius=2 * s,
                                fill=(31, 96, 160, 255) if (row + col) % 2 == 0 else (60, 130, 190, 255))
            d.line([(xx + 4) * s, (yy + 8) * s, (xx + 14) * s, (yy + 8) * s],
                   fill=(233, 242, 252, 255), width=max(1, int(2 * s)))

    # small conversion arrow badge
    d.ellipse(box(186, 176, 234, 224), fill=(232, 122, 46, 255))
    d.polygon(poly([(198, 192), (214, 200), (198, 208)]), fill=(255, 255, 255, 255))
    d.rounded_rectangle(box(196, 197, 210, 203), radius=1 * s, fill=(255, 255, 255, 255))
    return img


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img = build()
    img.save(OUT, format="ICO", sizes=[(16, 16), (32, 32), (48, 48),
                                        (64, 64), (128, 128), (256, 256)])
    print(f"icon: {OUT} ({OUT.stat().st_size} bytes)")
    png = OUT.parent / "app.png"
    img.save(png)
    print(f"preview: {png}")


if __name__ == "__main__":
    main()
