#!/usr/bin/env python3
"""Draw the phone page icons (relay/static/icon*.png, apple-touch-icon.png, icon.svg): a receipt on Swiss red."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "relay" / "static"
RED, PAPER, INK = (226, 0, 26), (252, 252, 249), (28, 28, 26)


def shape(s):
    """Receipt outline (zigzag bottom) and its ink lines, in a 0..s square."""
    x0, x1, y0, y1 = 0.30 * s, 0.70 * s, 0.17 * s, 0.80 * s
    teeth, depth = 5, 0.045 * s
    pts = [(x0, y0), (x1, y0), (x1, y1)]
    step = (x1 - x0) / teeth
    for i in range(teeth):
        pts += [(x1 - step * (i + 0.5), y1 + depth), (x1 - step * (i + 1), y1)]
    lines = [(x0 + 0.06 * s, y0 + (0.10 + 0.085 * i) * s, x1 - (0.06 + (0.08 if i % 2 else 0)) * s) for i in range(5)]
    return pts, lines


def png(size, radius, name, pad=0.0):
    big = size * 4
    im = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, big - 1, big - 1], radius=radius * 4, fill=RED)
    pts, lines = shape(big)
    d.polygon(pts, fill=PAPER)
    for x0, y, x1 in lines:
        d.rounded_rectangle([x0, y, x1, y + 0.03 * big], radius=0.015 * big, fill=INK)
    im.resize((size, size), Image.LANCZOS).save(OUT / name)


def svg():
    s = 512
    pts, lines = shape(s)
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    rects = "".join(f'<rect x="{x0:.1f}" y="{y:.1f}" width="{x1 - x0:.1f}" height="{0.03 * s:.1f}" rx="{0.015 * s:.1f}" fill="#1C1C1A"/>'
                    for x0, y, x1 in lines)
    (OUT / "icon.svg").write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {s} {s}"><rect width="{s}" height="{s}" rx="112" '
                                  f'fill="#E2001A"/><polygon points="{poly}" fill="#FCFCF9"/>{rects}</svg>\n')


png(192, 0, "icon-192.png")          # maskable: the launcher rounds the corners itself
png(512, 0, "icon-512.png")
png(180, 0, "apple-touch-icon.png")
svg()
print("icons written to", OUT)
