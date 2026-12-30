"""Hình trên giao diện (ô túi đồ, chấm bi) không được đọc thành chữ."""
import asyncio
import unittest

from PIL import Image, ImageDraw, ImageFont

from ocr_engine import LineFilter, WindowsOcr, _is_junk_word
from tests.corpus import bgr
from tests.fake_ui import inventory


def read(img):
    blocks = asyncio.run(WindowsOcr("en-US").recognize(bgr(img), LineFilter()))
    return [ln.text for b in blocks for ln in b.lines if sum(c.isalpha() for c in ln.text) >= 2]


class JunkWordTests(unittest.TestCase):
    def test_rows_of_boxes_are_junk(self):
        for w in ("oooooooobb", "DDDDDDDDDD", "oooaoooooo", "ooaooaoooo", "oaoooooo", "oooo", "OC",
                  ":ooooaod", "•aoooaoc", "ooo-"):
            self.assertTrue(_is_junk_word(w), w)

    def test_real_words_are_kept(self):
        for w in ("cocoa", "cocoon", "good", "Noooooo!", "Aaaaah", "Ooooh!", "Hahaha", "10000", "coded",
                  "decode", "Boo", "Doge", "Occult", "Dodge", "BOOO!"):
            self.assertFalse(_is_junk_word(w), w)


class InventoryTests(unittest.TestCase):
    def test_empty_inventory_yields_no_text(self):
        bright_edge = dict(sky="#101830", slot="#2b3a9e", edge="#6f86ff")
        bright_sky = dict(sky="#6fb0e8", slot="#33459f", edge="#20264d")
        for cell, look in ((40, bright_edge), (44, bright_edge), (48, bright_edge),
                           (52, bright_sky), (56, bright_sky), (64, bright_sky)):
            with self.subTest(cell=cell, look=look):
                self.assertEqual(read(inventory(cell=cell, rows=4, items=True, **look)), [])

    def test_huge_line_without_any_real_word_is_dropped(self):
        im = Image.new("RGB", (900, 300), "#202040")
        d = ImageDraw.Draw(im)
        d.text((40, 20), "oxcf bboof", font=ImageFont.truetype("arial.ttf", 90), fill="white")
        d.text((40, 180), "Game Over", font=ImageFont.truetype("arial.ttf", 90), fill="white")
        self.assertEqual(read(im), ["Game Over"])

    def test_text_next_to_inventory_is_still_read(self):
        im = inventory(cell=52, rows=4, at=(20, 60))
        ImageDraw.Draw(im).text((40, 15), "Inventory", font=ImageFont.truetype("comic.ttf", 26), fill="white")
        self.assertEqual(read(im), ["Inventory"])


if __name__ == "__main__":
    unittest.main()
