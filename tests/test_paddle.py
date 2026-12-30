"""Bộ đọc chữ GPU. Bỏ qua nếu máy không chạy được DirectML."""
import asyncio
import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ocr_engine import LineFilter
from tests.corpus import IMAGES, SCREEN, bgr, cases, text_box
from tests.fake_ui import inventory

try:
    from ocr_paddle import PaddleOcr
    OCR = PaddleOcr("en-US")
except Exception as e:  # noqa: BLE001
    OCR, WHY = None, str(e)
else:
    WHY = ""


def read(img):
    return [b.text for b in asyncio.run(OCR.recognize(bgr(img), LineFilter())) if sum(c.isalpha() for c in b.text) >= 2]


def screen(text, size=24, at=(500, 400), bg="#203050"):
    im = Image.new("RGB", SCREEN, bg)
    ImageDraw.Draw(im).text(at, text, font=ImageFont.truetype("segoeui.ttf", size), fill="white")
    return im


@unittest.skipIf(OCR is None, f"không có GPU phù hợp: {WHY}")
class PaddleTests(unittest.TestCase):
    def test_corpus_at_least_95_percent_and_no_junk(self):
        total, wrong, junk = 0, [], []
        for name, img, expected in cases():
            got = read(img)
            total += len(expected)
            wrong += [(name, e) for e in expected if e not in got]
            junk += [(name, g) for g in got if g not in expected]
        report = f"đúng {total - len(wrong)}/{total}; hụt {wrong}; thừa {junk}"
        self.assertGreaterEqual((total - len(wrong)) / total, 0.95, report)
        self.assertLessEqual(len(junk), len(wrong), report)

    def test_inventory_grid_is_not_text(self):
        self.assertEqual(read(inventory(cell=52, rows=4, sky="#6fb0e8", slot="#33459f", edge="#20264d")), [])

    def test_text_changed_in_place_is_read_again(self):
        self.assertEqual(read(screen("Damage dealt: 100")), ["Damage dealt: 100"])
        self.assertEqual(read(screen("Damage dealt: 108")), ["Damage dealt: 108"])
        self.assertEqual(read(screen("Damage dealt: 10")), ["Damage dealt: 10"])

    def test_unchanged_lines_are_not_read_again(self):
        img = screen("Welcome back, traveler")
        read(img)
        before = OCR.lines_read
        self.assertEqual(read(img), ["Welcome back, traveler"])
        self.assertEqual(OCR.lines_read, before)

    def test_still_text_keeps_its_exact_place_between_full_and_partial_scans(self):
        im = Image.open(IMAGES / "terraria_rope.png").convert("RGB")
        im.paste(text_box("Follow the merchant", width=230, bg="#402050"), (900, 700))
        find = lambda blocks: next(b.bbox for b in blocks if "merchant" in b.text)
        full = find(asyncio.run(OCR.recognize(bgr(im))))
        before = OCR.lines_read
        for left, top in ((860, 680), (871, 663), (905, 700)):
            crop = im.crop((left, top, left + 350, top + 120))
            x, y, w, h = find(asyncio.run(OCR.recognize(bgr(crop), origin=(left, top))))
            self.assertEqual((x + left, y + top, w, h), full)
        self.assertEqual(OCR.lines_read, before)

    def test_one_digit_changing_over_a_moving_background(self):
        rng = np.random.default_rng(1)
        for text in ("Damage dealt: 100", "Damage dealt: 108", "Damage dealt: 106", "Damage dealt: 10"):
            noise = np.asarray(Image.fromarray(rng.integers(0, 60, (30, 60), np.uint8)).resize(SCREEN, Image.BICUBIC))
            im = np.clip(np.asarray(screen(text)).astype(int) + noise[:, :, None] - 30, 0, 255).astype(np.uint8)
            self.assertIn(text, read(Image.fromarray(im)))

    def test_text_growing_by_one_character_is_read_again(self):
        for text in ("The old wizard sat", "The old wizard sat u", "The old wizard sat up", "The old wizard sat up."):
            self.assertEqual(read(screen(text)), [text])

    def test_small_labels_on_full_screen(self):
        im = Image.open(IMAGES / "terraria_rope.png").convert("RGB")  # cảnh game thật
        d = ImageDraw.Draw(im)
        for i, text in enumerate(("Spirit Shielding", "Extra Charge", "Healing Rite")):
            d.rectangle((800 + i * 140, 700, 920 + i * 140, 726), fill="#40482c")
            d.text((806 + i * 140, 704), text, font=ImageFont.truetype("segoeuib.ttf", 13), fill="white")
        got = read(im)
        for text in ("Spirit Shielding", "Extra Charge", "Healing Rite"):
            self.assertIn(text, got)

    def test_single_line_on_an_empty_screen(self):
        for bg in ("#203050", "#000000", "#3b2a1a"):
            for size in (16, 24, 40):
                with self.subTest(bg=bg, size=size):
                    self.assertEqual(read(screen("Your quest awaits", size=size, bg=bg)), ["Your quest awaits"])

    def test_blank_and_tiny_images(self):
        self.assertEqual(read(Image.new("RGB", SCREEN, "#101010")), [])
        self.assertEqual(read(Image.new("RGB", (9, 7), "#101010")), [])

    def test_font_size_estimate(self):
        for size in (16, 24, 40):
            b = asyncio.run(OCR.recognize(bgr(screen("Your quest awaits", size=size))))[0]
            self.assertLess(abs(b.font_px - size) / size, 0.2, f"{size} -> {b.font_px}")

    def test_statistics_lines_are_skipped_and_remembered(self):
        self.assertEqual(read(screen("FPS 60 ping 46ms")), [])
        self.assertEqual(len(OCR.skipped), 1)


if __name__ == "__main__":
    unittest.main()
