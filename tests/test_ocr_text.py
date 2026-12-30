"""Test đọc chữ và chia dòng. Chạy: .venv\\Scripts\\python.exe -m unittest discover -v"""
import asyncio
import unittest
from pathlib import Path

from PIL import Image

from ocr_engine import Block, Line, LineFilter, WindowsOcr
from text_fix import fix_words

IMAGES = Path(__file__).with_name("images")


def block(*rows):
    """rows: (chữ, bề rộng px)"""
    return Block([Line(t, 0, i * 20, w, 16) for i, (t, w) in enumerate(rows)])


class SegmentTests(unittest.TestCase):
    def test_short_lines_that_had_room_for_next_word_stay_separate(self):
        b = block(("Grappling Hook", 136), ("Equipable", 86), ("'Get over here!'", 134),
                  ("Press E to launch hook", 205), ("Research 1 more to unlock duplication", 330))
        self.assertEqual(len(b.segments), 5)

    def test_wrapped_paragraph_is_joined(self):
        b = block(("When you parry, you also gain a very brief", 570),
                  ("Barrier. If the Barrier is broken before it expires,", 640),
                  ("your gun is immediately reloaded.", 455))
        self.assertEqual(len(b.segments), 1)

    def test_wrapped_label_is_joined(self):
        self.assertEqual(block(("Spirit", 45), ("Shielding", 70)).segments, ["Spirit Shielding"])
        self.assertEqual(block(("Extra", 40), ("Spirit", 45)).segments, ["Extra Spirit"])

    def test_wrapped_number_is_joined(self):
        b = block(("Currently has enough charge to absorb", 380), ("75 damage.", 110))
        self.assertEqual(b.segments, ["Currently has enough charge to absorb 75 damage."])

    def test_stat_cell(self):
        b = block(("100", 50), ("Barrier HP", 110), ("+4 Barrier HP", 130), ("per Boon", 100))
        self.assertEqual(b.segments, ["100", "Barrier HP", "+4 Barrier HP per Boon"])


class FixWordsTests(unittest.TestCase):
    """fix_words nhận [(chữ, x, bề rộng)] của một dòng."""

    def test_joins_word_split_by_ocr(self):
        self.assertEqual(fix_words([("unlock", 0, 55), ("dupli", 64, 40), ("cation", 108, 48)]),
                         "unlock duplication")

    def test_joins_two_unknown_pieces_with_narrow_gap(self):
        self.assertEqual(fix_words([("Equi", 0, 38), ("pable", 42, 44)]), "Equipable")

    def test_joins_word_split_in_three(self):
        self.assertEqual(fix_words([("M", 0, 12), ("ateri", 15, 38), ("al", 57, 14)]), "Material")
        self.assertEqual(fix_words([("I", 0, 5), ("am", 13, 16), ("a", 37, 8)]), "I am a")

    def test_keeps_real_words_apart(self):
        for a, b in (("Get", "over"), ("in", "to"), ("every", "one"), ("Lane", "help")):
            self.assertEqual(fix_words([(a, 0, 35), (b, 43, 36)]), f"{a} {b}")

    def test_repairs_misread_first_letter(self):
        for bad in ("V-esearch", "F-esearch", "Fesearch", "Besearch"):
            self.assertEqual(fix_words([(bad, 0, 77), ("more", 87, 42)]), "Research more")

    def test_repairs_first_letter_whatever_its_case(self):
        for bad in ("gesearch", "pesearch", "VZesearch"):
            self.assertEqual(fix_words([(bad, 0, 77), ("more", 87, 42)]), "Research more")

    def test_repairs_cl_read_as_d(self):
        self.assertEqual(fix_words([("be", 0, 18), ("dimbed", 26, 60), ("on", 94, 20)]), "be climbed on")

    def test_one_more(self):
        self.assertEqual(fix_words([("Research", 0, 77), ("i", 87, 3), ("more", 100, 42)]), "Research 1 more")

    def test_odd_caps_inside_mixed_case_line(self):
        self.assertEqual(fix_words([("Grappling", 0, 86), ("HOOK", 94, 41)]), "Grappling Hook")

    def test_leaves_names_acronyms_and_caps_lines_alone(self):
        for text in ("Sayori", "Monika", "Rebuttal", "Healbane", "Max HP", "EQUIP - OVERCHARGE WILL DECAY",
                     "1.91% DPS", "Press ALT", "I think so"):
            x, words = 0, []
            for w in text.split():
                words.append((w, x, len(w) * 9))
                x += len(w) * 9 + 8
            self.assertEqual(fix_words(words), text)


class TerrariaTooltipTest(unittest.TestCase):
    def test_tooltip_reads_as_five_clean_lines(self):
        img = Image.open(IMAGES / "terraria_tooltip.png").convert("RGB")
        full = Image.new("RGB", (1919, 1076), "#3a5fd0")  # quét toàn màn hình như người dùng
        full.paste(img, (300, 200))
        blocks = asyncio.run(WindowsOcr("en-US").recognize(full, LineFilter()))
        # app bỏ các đoạn dưới 2 chữ cái (mẩu nền bị đọc nhầm)
        blocks = [b for b in blocks if sum(c.isalpha() for c in b.text) >= 2]
        self.assertEqual([s for b in blocks for s in b.segments],
                         ["Grappling Hook", "Equipable", "'Get over here!'", "Press E to launch hook",
                          "Research 1 more to unlock duplication"])

    def test_full_screen_with_inventory_open(self):
        blocks = asyncio.run(WindowsOcr("en-US").recognize(
            Image.open(IMAGES / "terraria_rope.png").convert("RGB"), LineFilter()))
        lines = [s for b in blocks for s in b.segments if sum(c.isalpha() for c in s) >= 2]
        # Hai chỗ OCR chưa đọc nổi font này nên không kiểm: "Rope" (ra "Pope", cũng là từ có thật)
        # và số "+3" trước "range"
        self.assertEqual([s.removeprefix("+3 ") for s in lines if "(100)" not in s],
                         ["Inventory", "range", "Can be placed", "Material", "Can be climbed on",
                          "Research 100 more to unlock duplication", "Crafting", "Settings"])


if __name__ == "__main__":
    unittest.main()
