"""Bản dịch mang màu chữ của game, luôn đọc được và không nhấp nháy."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import app
from ocr_engine import Block, Line, readable, sample_colors, text_color
from tests.corpus import IMAGES, bgr
from tests.test_light import ScanCase
from tests.test_paddle import OCR, WHY


def rgb(color):
    return np.array([int(color[i:i + 2], 16) for i in (1, 3, 5)])


def drawn(fg, bg, size=20, font="segoeui.ttf", outline=None, stroke=0, text="Finch Staff"):
    """Ảnh một dòng chữ và khung chữ sát nét như bộ đọc trả về."""
    im = Image.new("RGB", (700, 120), bg)
    d, f = ImageDraw.Draw(im), ImageFont.truetype(font, size)
    kw = dict(font=f, stroke_width=stroke)
    d.text((40, 30), text, fill=fg, stroke_fill=outline, **kw)
    x0, y0, x1, y1 = d.textbbox((40, 30), text, **kw)
    return bgr(im), (int(x0) - 1, int(y0) - 1, int(x1 - x0) + 2, int(y1 - y0) + 2)


def found(img, box):
    return text_color(img, box, sample_colors(img, box)[0])


def contrast(a, b):
    def lum(c):
        c = rgb(c) / 255
        c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
        return float(c @ [0.2126, 0.7152, 0.0722])
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class TextColorTests(unittest.TestCase):
    def test_known_colours(self):
        cases = [
            ("nhỏ, không viền", dict(fg="#ffd700", bg="#1b1b5e", size=15)),
            ("vừa, không viền", dict(fg="#6ee7a0", bg="#202020", size=22)),
            ("to đậm", dict(fg="#ff4040", bg="#101820", size=60, font="arialbd.ttf")),
            ("chữ tối nền sáng", dict(fg="#7a1f1f", bg="#f3ead2", size=20)),
            ("xám viền đen", dict(fg="#808080", bg="#3a3a8c", size=24, outline="#101018", stroke=1, font="arialbd.ttf")),
            ("trắng viền hồng", dict(fg="#ffffff", bg="#7080c0", size=26, outline="#bb5599", stroke=3,
                                      font="calibrib.ttf")),
            ("vàng viền đen, to", dict(fg="#ecc700", bg="#3a3a8c", size=40, outline="#000000", stroke=2,
                                        font="arialbd.ttf")),
        ]
        for name, kw in cases:
            with self.subTest(name):
                got = found(*drawn(**kw))
                self.assertIsNotNone(got)
                self.assertLess(np.abs(rgb(got) - rgb(kw["fg"])).max(), 45, f"{name}: {got}")

    def test_letters_as_pale_as_the_background_take_the_outline_colour(self):
        """Chữ trắng trên nền hồng nhạt chỉ đọc được nhờ viền; app không vẽ viền nên dùng màu viền."""
        got = found(*drawn("#ffffff", "#ffe6f4", size=26, outline="#bb5599", stroke=3, font="calibrib.ttf"))
        self.assertLess(np.abs(rgb(got) - rgb("#bb5599")).max(), 45, got)

    def test_not_sure_when_there_is_no_text(self):
        self.assertIsNone(text_color(np.full((40, 200, 3), 90, np.uint8), (10, 5, 150, 25), "#5a5a5a"))

    def test_box_partly_outside_the_picture(self):
        img, (x, y, w, h) = drawn("#ffd700", "#1b1b5e")
        cut = img[y + 3:, x + 3:]
        got = text_color(cut, (-3, -3, w, h), "#1b1b5e")
        self.assertLess(np.abs(rgb(got) - rgb("#ffd700")).max(), 45, got)
        self.assertIsNone(text_color(img, (900, 10, 50, 20), "#1b1b5e"))


@unittest.skipUnless(OCR, WHY)
class RealGameColorTests(unittest.TestCase):
    """Màu đúng ghi theo mắt nhìn ảnh, không theo kết quả của máy."""
    GREY = ("Music", "Sound", "Ambient", "Interface", "Video", "Cursor", "Controls", "Achievements", "Close Menu",
            "Save", "Zoom: 100", "UI Scale", "Autosave", "Autopause", "Pause When", "Activate Set", "Smart Doors")
    WHITE = ("Settings Menu", "Volume", "Gameplay", "Equipable", "Press E", "'Get over", "Weak", "Uses 10", "Summons a",
             "Creative", "Potions", "Can be", "Rope", "Material")
    PURPLE = ("Finch Staff", "Grappling Hook")
    PINK = ("Research",)

    @staticmethod
    def kind(color):
        r, g, b = (int(v) for v in rgb(color))
        if max(r, g, b) - min(r, g, b) <= 30:
            return "white" if min(r, g, b) >= 155 else "grey" if min(r, g, b) >= 85 else "black"
        if b > r + 20 and b > g + 20:
            return "purple"
        if r > g + 40 and b > g:
            return "pink"
        return "yellow" if r > b + 80 and g > b + 80 else "other"

    def test_terraria(self):
        want = {**dict.fromkeys(self.GREY, "grey"), **dict.fromkeys(self.WHITE, "white"), "General": "yellow",
                **dict.fromkeys(self.PURPLE, "purple"), **dict.fromkeys(self.PINK, "pink")}
        checked, wrong = 0, []
        for name in ("finch", "rope", "tooltip", "settings"):
            img = bgr(Image.open(IMAGES / f"terraria_{name}.png").convert("RGB"))
            for b in asyncio.run(OCR.recognize(img)):
                for ln in b.lines:
                    kind = next((k for start, k in want.items() if ln.text.startswith(start)), None)
                    if kind is None:
                        continue
                    checked += 1
                    got = found(img, tuple(int(v) for v in (ln.x, ln.y, ln.w, ln.h)))
                    if got is None or self.kind(got) != kind:
                        wrong.append((name, ln.text, kind, got))
        self.assertGreater(checked, 35)
        self.assertEqual(wrong, [])


class ReadableTests(unittest.TestCase):
    def test_clear_colours_are_kept(self):
        self.assertEqual(readable("#ffd700", "#1b1b5e"), "#ffd700")
        self.assertEqual(readable("#7a1f1f", "#f3ead2"), "#7a1f1f")

    def test_faint_colours_are_lifted_and_keep_their_hue(self):
        for color, bg in (("#6e6ca8", "#1b1b5e"), ("#787878", "#3a3a8c"), ("#ffe080", "#f3ead2"), ("#808080", "#808080")):
            with self.subTest(color=color, bg=bg):
                got = readable(color, bg)
                self.assertGreaterEqual(contrast(got, bg), 4.5)
        r, g, b = rgb(readable("#6e6ca8", "#1b1b5e"))
        self.assertTrue(b > r and b > g)


class PaintTests(unittest.TestCase):
    def paint(self, b, fg):
        img, box = drawn(fg, "#3a3a8c", size=26, font="arialbd.ttf")
        b.lines = [Line("Finch Staff", *box)]
        return app._paint(b, img)

    def test_still_text_keeps_its_colour_until_it_really_changes(self):
        b = Block([Line("Finch Staff", 0, 0, 1, 1)])
        self.assertTrue(self.paint(b, "#808080"))
        first = b.ink
        self.assertFalse(self.paint(b, "#989898"))  # chữ Terraria tự sáng tối nhẹ
        self.assertEqual(b.ink, first)
        self.assertTrue(self.paint(b, "#ecc700"))   # mục menu vừa được chọn
        self.assertGreater(rgb(b.ink)[0], 200)

    def test_known_colour_is_not_worked_out_again_while_it_is_still_there(self):
        """Nền động sau chữ: tính lại màu của mọi dòng ở mỗi lần quét thì tốn CPU của game."""
        img, box = drawn("#ffd700", "#1b1b5e", size=26)
        b = Block([Line("Finch Staff", *box)])
        app._paint(b, img)
        real, calls = app.text_color, []
        app.text_color = lambda *a: calls.append(a) or real(*a)
        try:
            for shade in (20, 35, 50):
                moved = img.copy()
                moved[(img == img[0, 0]).all(axis=2)] = (94 + shade, 27, 27 + shade)
                app._paint(b, moved)
        finally:
            app.text_color = real
        self.assertEqual(len(calls), 0)

    def test_tracking_keeps_the_colour(self):
        prev, b = (Block([Line("Finch Staff", 10, 10, 100, 20, [20])]) for _ in range(2))
        prev.bg, prev.fg, prev.ink = "#1b1b5e", "#ffffff", "#ffd700"
        app._track(b, prev, 1.0)
        self.assertEqual(b.ink, "#ffd700")


class HoverTests(ScanCase):
    def test_colour_change_alone_reaches_the_screen(self):
        """Rê chuột qua mục menu: chữ y nguyên, chỉ màu đổi."""
        def show(fg):
            img = Image.new("RGB", (320, 160), "#3a3a8c")
            ImageDraw.Draw(img).text((20, 14), "Finch Staff", fill=fg, font=ImageFont.truetype("arialbd.ttf", 22))
            self.screen.picture = np.dstack([bgr(img), np.zeros((160, 320), np.uint8)])

        def inks():
            out = []
            while not self.worker.app.events.empty():
                e = self.worker.app.events.get()
                if e[0] == "result" and e[1]:
                    out.append(e[1][0].ink)
            return out
        show("#808080")
        time.sleep(1.2)
        inks()
        show("#ecc700")
        time.sleep(1.0)
        got = inks()
        self.assertTrue(got)
        self.assertGreater(rgb(got[-1])[0], 200)


class SettingTests(unittest.TestCase):
    def shown(self, mode, custom="#00ff00", match_bg=True, ink="#ffd700"):
        b = Block([Line("Finch Staff", 5, 5, 100, 20, [20])])
        b.bg, b.fg, b.ink = "#1b1b5e", "#ffffff", ink
        return app._box_colors(b, match_bg, mode, custom)

    def test_modes(self):
        self.assertEqual(self.shown("game"), ("#1b1b5e", "#ffd700"))
        self.assertEqual(self.shown("game", ink=None), ("#1b1b5e", "#ffffff"))
        self.assertEqual(self.shown("bw"), ("#1b1b5e", "#ffffff"))
        self.assertEqual(self.shown("custom"), ("#1b1b5e", "#00ff00"))
        self.assertEqual(self.shown("game", match_bg=False), (app.BOX_BG, "#ffd700"))
        self.assertEqual(self.shown("bw", match_bg=False), (app.BOX_BG, app.BOX_FG))

    def test_faint_game_colour_is_lifted(self):
        self.assertGreaterEqual(contrast(self.shown("game", ink="#6e6ca8")[1], "#1b1b5e"), 4.5)

    def test_choice_is_saved_and_broken_values_are_ignored(self):
        real = app.CONFIG_PATH
        with tempfile.TemporaryDirectory() as d:
            app.CONFIG_PATH = Path(d) / "config.json"
            try:
                def load(**kw):
                    app.CONFIG_PATH.write_text(json.dumps(kw), encoding="utf-8")
                    a = app.App.__new__(app.App)
                    a.ocr_langs = ["en-US"]
                    a.cfg = dict(app.DEFAULT_COLORS, region=None, ocr_lang="en-US", hotkeys={})
                    a._load_config()
                    return a.cfg["text_color"], a.cfg["custom_color"]
                self.assertEqual(load(text_color="custom", custom_color="#12ab34"), ("custom", "#12ab34"))
                self.assertEqual(load(text_color="cầu vồng", custom_color="đỏ"), tuple(app.DEFAULT_COLORS.values()))
                self.assertEqual(load(text_color=5, custom_color=None), tuple(app.DEFAULT_COLORS.values()))
            finally:
                app.CONFIG_PATH = real


if __name__ == "__main__":
    unittest.main()
