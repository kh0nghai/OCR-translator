"""Dòng nào dịch riêng, dòng nào là câu bị ngắt phải nối lại."""
import unittest

from ocr_engine import Line, group_lines


def texts(*rows, pitch=22, center=False, h=16):
    """rows: (chữ, bề rộng px). Trả về chữ của từng khung sau khi gộp."""
    wide = max(w for _, w in rows)
    lines = [Line(t, (wide - w) / 2 if center else 0, i * pitch, w, h) for i, (t, w) in enumerate(rows)]
    return [b.text for b in group_lines(lines)]


class SeparateLines(unittest.TestCase):
    def test_centered_menu(self):
        items = [("General", 137), ("Interface", 131), ("Video", 83), ("Cursor", 105), ("Controls", 128),
                 ("Achievements", 203), ("Close Menu", 180), ("Save & Exit", 180)]
        self.assertEqual(texts(*items, center=True, pitch=52, h=34), [t for t, _ in items])

    def test_centered_options(self):
        items = [("Gameplay", 84), ("Autosave On", 107), ("Autopause Off", 122), ("Pause When Unfocused: On", 240),
                 ("Activate Set Bonuses: Down", 242), ("Smart Doors: Enabled", 197), ("Hover Controls: Hold", 186)]
        self.assertEqual(texts(*items, center=True, pitch=25), [t for t, _ in items])

    def test_left_aligned_menu_of_similar_widths(self):
        items = [("New Game", 90), ("Load Game", 95), ("Settings", 78), ("Quit to Desktop", 140)]
        self.assertEqual(texts(*items), [t for t, _ in items])

    def test_item_tooltip(self):
        items = [("Rope (100)", 91), ("+3 range", 79), ("Can be placed", 124), ("Material", 72),
                 ("Can be climbed on", 162), ("Research 100 more to unlock duplication", 353)]
        self.assertEqual(texts(*items), [t for t, _ in items])

    def test_long_line_in_a_list_does_not_swallow_the_next(self):
        items = [("Grappling Hook", 136), ("Equipable", 86), ("Research 1 more to unlock duplication", 330),
                 ("Material", 72)]
        self.assertEqual(texts(*items), [t for t, _ in items])

    def test_brand_name_starting_with_a_small_letter(self):
        items = [("Access.", 60), ("tModLoader (27)", 62)]
        self.assertEqual(texts(*items), [t for t, _ in items])

    def test_stat_list(self):
        items = [("+20% Melee Resist", 260), ("-2s Parry Cooldown", 265), ("+Rebuttal Passive", 245)]
        self.assertEqual(texts(*items), [t for t, _ in items])


class WrappedText(unittest.TestCase):
    def test_paragraph_wrapped_before_a_capital(self):
        rows = [("When you parry, you also gain a very brief", 570),
                ("Barrier. If the Barrier is broken before it expires,", 640), ("your gun is immediately reloaded.", 455)]
        self.assertEqual(texts(*rows), [" ".join(t for t, _ in rows)])

    def test_new_sentence_starting_on_a_new_line_stays_with_paragraph(self):
        rows = [("I wonder if anyone will even notice that I'm late.", 500), ("Maybe I should just run there", 300)]
        self.assertEqual(texts(*rows), [" ".join(t for t, _ in rows)])

    def test_number_continues_sentence(self):
        rows = [("Currently has enough charge to absorb", 380), ("75 damage.", 110)]
        self.assertEqual(texts(*rows), ["Currently has enough charge to absorb 75 damage."])

    def test_two_line_centered_label(self):
        self.assertEqual(texts(("Spirit", 45), ("Shielding", 70), center=True), ["Spirit Shielding"])
        self.assertEqual(texts(("Ammo Reloaded", 175), ("On Barrier break", 172), center=True),
                         ["Ammo Reloaded On Barrier break"])

    def test_stat_cell(self):
        rows = [("100", 50), ("Barrier HP", 110), ("+4 Barrier HP", 130), ("per Boon", 100)]
        self.assertEqual(texts(*rows, center=True), ["100", "Barrier HP", "+4 Barrier HP per Boon"])


class ColumnTests(unittest.TestCase):
    ROWS = [("Volume", 62), ("Music: 100%", 110), ("Ambient: 100%", 128)]

    def blocks(self, center):
        wide = max(w for _, w in self.ROWS)
        return group_lines([Line(t, 100 + ((wide - w) / 2 if center else 0), i * 25, w, 16)
                            for i, (t, w) in enumerate(self.ROWS)])

    def test_centered_column_offers_its_full_width(self):
        for b in self.blocks(center=True):
            self.assertTrue(b.centered)
            self.assertEqual(b.column_w, 128)

    def test_heading_that_sticks_out_does_not_belong_to_the_column(self):
        lines = [Line("Volume", 200, 0, 62, 16)] + [
            Line(t, 100, i * 25, w, 16) for i, (t, w) in enumerate((("Music: 100%", 110), ("Sound: 100%", 112)), 1)]
        self.assertEqual([b.column_w for b in group_lines(lines)], [0, 162, 162])

    def test_left_aligned_column(self):
        for b in self.blocks(center=False):
            self.assertFalse(b.centered)
            self.assertEqual(b.column_w, 128)


if __name__ == "__main__":
    unittest.main()
