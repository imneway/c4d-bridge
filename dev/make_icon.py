"""Draws plugin/c4dbridge/res/icon.png, the icon of C4D Bridge in Cinema 4D's menus (64 x 64,
shown at 32 x 32 or at double size on high-resolution screens). Needs Pillow; only for
redrawing the icon, the plugin itself just loads the PNG."""
import os
import sys
from PIL import Image, ImageDraw

N = 1024                      # drawn large, then shrunk for smooth edges
GREY = (222, 222, 222, 255)
BLUE = (79, 150, 255, 255)


def icon(size=64):
    im = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w = int(N * 0.085)                                   # line width
    left, right, deck = int(N * 0.10), int(N * 0.90), int(N * 0.66)
    # arch over the deck
    d.arc([left, int(N * 0.20), right, deck + int(N * 0.46)], 180, 360, fill=GREY, width=w)
    # hangers between arch and deck
    for x in (0.32, 0.5, 0.68):
        X = int(N * x)
        d.line([X, int(N * 0.30) if x == 0.5 else int(N * 0.36), X, deck], fill=GREY, width=int(w * 0.6))
    # deck, in the accent colour
    d.rounded_rectangle([int(N * 0.04), deck - w // 2, int(N * 0.96), deck + w // 2], radius=w // 2, fill=BLUE)
    # piers
    for x in (0.16, 0.84):
        X = int(N * x)
        d.rounded_rectangle([X - w // 2, deck, X + w // 2, int(N * 0.90)], radius=w // 3, fill=GREY)
    return im.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(os.path.dirname(here), "plugin", "c4dbridge", "res", "icon.png")
    icon().save(out)
    if len(sys.argv) > 1:     # a preview on Cinema 4D's grey, at 32 and 64
        bg = Image.new("RGBA", (140, 80), (51, 51, 51, 255))
        bg.alpha_composite(icon(32), (12, 24))
        bg.alpha_composite(icon(64), (62, 8))
        bg.resize((560, 320), Image.NEAREST).save(sys.argv[1])
    print(out)
