"""Draws plugin/c4dbridge/res/icon.png, the icon of C4D Bridge in Cinema 4D's menus (64 x 64,
shown at 32 x 32 or at double size on high-resolution screens): Lucide's "workflow" icon,
https://lucide.dev/icons/workflow (ISC License, Copyright (c) Lucide Icons and Contributors).
Needs Pillow; only for redrawing the icon, the plugin itself just loads the PNG."""
import os
import sys
from PIL import Image, ImageDraw

N = 1536                      # drawn large, then shrunk for smooth edges
K = N / 24                    # Lucide draws on a 24 x 24 grid with lines 2 wide
GREY = (222, 222, 222, 255)


def icon(size=64):
    im = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w = round(2 * K)

    def p(x, y):
        return round(x * K), round(y * K)

    def dot(x, y):            # round line ends
        d.ellipse([*p(x - 1, y - 1), *p(x + 1, y + 1)], fill=GREY)

    # <rect width="8" height="8" x="3" y="3" rx="2" /> and the one at 13,13 (stroke centred on the edge)
    for x, y in ((3, 3), (13, 13)):
        d.rounded_rectangle([*p(x - 1, y - 1), *p(x + 9, y + 9)], radius=round(3 * K), outline=GREY, width=w)
    # <path d="M7 11v4a2 2 0 0 0 2 2h4" />
    d.line([*p(7, 11), *p(7, 15)], fill=GREY, width=w)
    d.arc([*p(6, 12), *p(12, 18)], 90, 180, fill=GREY, width=w)   # corner of radius 2 around 9,15; PIL draws the width inwards
    d.line([*p(9, 17), *p(13, 17)], fill=GREY, width=w)
    for x, y in ((7, 11), (13, 17)):
        dot(x, y)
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
