"""Sửa lỗi vặt trên cả dòng chữ (bộ đọc GPU không cho biết khe giữa các từ)."""
import unittest

from text_fix import fix_text


class FixTextTests(unittest.TestCase):
    def check(self, pairs):
        for bad, good in pairs:
            self.assertEqual(fix_text(bad), good)

    def test_digits_read_as_letters(self):
        self.check([("Research 1oo more to unlock", "Research 100 more to unlock"),
                    ("Research loo more to unlock", "Research 100 more to unlock"),
                    ("Research I more to unlock", "Research 1 more to unlock"),
                    ("Il summon damage", "11 summon damage"), ("1l summon damage", "11 summon damage"),
                    ("World War II ends", "World War II ends"), ("Zoom: 1OO%", "Zoom: 100%"), ("Damage 1O", "Damage 10")])

    def test_words_glued_together(self):
        self.check([('"Ioversleptagain!"', '"I overslept again!"'),
                    ("MaybeIshouldjust run", "Maybe I should just run"),
                    ("Iwonder if", "I wonder if"),
                    ("I wonderif anyone will", "I wonder if anyone will"),
                    ("there beforethe first bellrings.", "there before the first bell rings.")])

    def test_words_split_apart(self):
        self.check([("Equi pable", "Equipable"), ("unlock dupli cation", "unlock duplication")])

    def test_small_confusions(self):
        self.check([("Ul Scale: 88%", "UI Scale: 88%"), ("Maybe l should run", "Maybe I should run")])

    def test_correct_text_is_untouched(self):
        for t in ("HP 100", "1.91% DPS", "Sayori", "Monika gave me", "Healbane", "Rebuttal", "Counterspell",
                  "Spellbreaker", "Can be placed", "UI Scale: 88% (88%)", "Pause When Unfocused: On",
                  "Autosave On", "Autofire: Off", "'Get over here!'", "Press E to launch hook", "deadlocklabs.gg",
                  "Level 10", "I am late", "Lane help", "+3 range", "Save & Exit", "Noooooo!", "Juggernaut",
                  "Look at the loot", "INFERNUS REND AND BURN", "Hyperdrive", "Thunderlord", "Natsuki", "Rope (100)"):
            self.assertEqual(fix_text(t), t)


if __name__ == "__main__":
    unittest.main()
