"""Draws the program's icon (a video camera with a green "download" badge) and writes installer\\app.ico.

The same picture is embedded in VideoDownloader.py as APP_ICON_B64 / APP_ICON_SMALL_B64 (window and taskbar):
after changing the drawing, run this file and paste the two printed values there. Needs Pillow.
"""
import base64
import io
import os

from PIL import Image, ImageDraw

SIZE = 1024
DARK = (32, 36, 44, 255)
GREEN = (22, 163, 74, 255)
WHITE = (255, 255, 255, 255)
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def draw():
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((16, 16, SIZE - 16, SIZE - 16), radius=190, fill=DARK)
    # camera: body plus the lens wedge on the right
    x, y, w, h = 120, 210, 790, 480
    body = int(w * 0.68)
    d.rounded_rectangle((x, y, x + body, y + h), radius=int(h * 0.18), fill=WHITE)
    d.polygon([(x + body + 24, y + h * 0.5), (x + w, y + h * 0.08), (x + w, y + h * 0.92)], fill=WHITE)
    # green badge with the down arrow
    d.ellipse((470, 470, 990, 990), fill=DARK)
    d.ellipse((500, 500, 960, 960), fill=GREEN)
    cx, top, bottom, width = 730, 575, 885, 110
    head_w, head_h = width * 2.5, (bottom - top) * 0.52
    d.rectangle((cx - width / 2, top, cx + width / 2, bottom - head_h + 2), fill=WHITE)
    d.polygon([(cx - head_w / 2, bottom - head_h), (cx + head_w / 2, bottom - head_h), (cx, bottom)], fill=WHITE)
    return image


def png_b64(side):
    out = io.BytesIO()
    draw().resize((side, side), Image.Resampling.LANCZOS).save(out, "PNG", optimize=True)
    return base64.b64encode(out.getvalue()).decode("ascii")


def write_ico(path):
    draw().resize((256, 256), Image.Resampling.LANCZOS).save(path, "ICO", sizes=[(s, s) for s in ICO_SIZES])


if __name__ == "__main__":
    write_ico(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico"))
    for name, side in (("APP_ICON_B64", 64), ("APP_ICON_SMALL_B64", 32)):
        print(name, png_b64(side))
