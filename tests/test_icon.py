"""The program's own icon (camera + down arrow) is used wherever the system shows it; the panda stays inside the window."""
import base64
import io
import os
import sys
import unittest

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import VideoDownloader as V

ICO = os.path.join(ROOT, "installer", "app.ico")
GREEN = (22, 163, 74)


def green_share(image):
    """Part of the picture taken by the green badge of the arrow."""
    data = image.convert("RGBA").resize((64, 64)).tobytes()
    pixels = [data[i:i + 4] for i in range(0, len(data), 4)]
    near = [p for p in pixels if p[3] > 200 and all(abs(p[i] - GREEN[i]) < 30 for i in range(3))]
    return len(near) / len(pixels)


def embedded(b64):
    return Image.open(io.BytesIO(base64.b64decode(b64)))


def text_of(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class AppIcon(unittest.TestCase):
    def test_the_icon_file_has_the_small_and_large_sizes_windows_asks_for(self):
        with Image.open(ICO) as ico:
            sizes = {w for w, _h in ico.info["sizes"]}
            self.assertGreaterEqual(sizes, {16, 24, 32, 48, 64, 256})
            self.assertGreater(green_share(ico), 0.08)

    def test_the_window_and_taskbar_show_the_program_icon(self):
        for b64, side in ((V.APP_ICON_B64, 64), (V.APP_ICON_SMALL_B64, 32)):
            image = embedded(b64)
            self.assertEqual(image.size, (side, side))
            self.assertGreater(green_share(image), 0.08)

    def test_the_logo_inside_the_window_is_still_the_panda(self):
        self.assertEqual(green_share(embedded(V.LOGO_HEADER_B64)), 0)

    def test_both_installers_use_the_program_icon(self):
        self.assertIn(r"SetupIconFile={#ProjectDir}\installer\app.ico", text_of("installer", "UniversalVideoDownloader.iss"))
        self.assertIn('"installer\\app.ico"', text_of("build_installer.ps1"))
        self.assertIn('"installer", "app.ico"', text_of("installer", "build_deb.py"))


if __name__ == "__main__":
    unittest.main()
