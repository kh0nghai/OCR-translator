"""Mô hình nhỏ hay lặp từ khi dịch nhãn ngắn (nút bấm, tên mục)."""
import unittest

from offline_translator import clean_short_output


class CleanShortOutputTests(unittest.TestCase):
    def test_repeats_are_collapsed(self):
        for out, src, want in (("Cài đặt Cài đặt", "Settings", "Cài đặt"),
                               ("Giao diện giao diện", "Interface", "Giao diện"),
                               ("Video Video", "Video", "Video"), ("Zoom Zoom Zoom", "Zoom", "Zoom"),
                               ("Video Video Video Video", "Video", "Video"),
                               ("Tướng General General General", "General", "Tướng"),
                               ("Tùy chọn Options", "Options", "Tùy chọn")):
            self.assertEqual(clean_short_output(out, src), want)

    def test_natural_repeats_and_names_are_kept(self):
        for out, src in (("Xa xa có ngôi làng", "There is a village far away"), ("Link", "Link"),
                         ("Từ từ thôi nào bạn ơi", "Take it slow my friend"),
                         ("Gặp Link ở cổng.", "Meet Link at the gate."), ("Con rồng", "Dragon")):
            self.assertEqual(clean_short_output(out, src), out)


if __name__ == "__main__":
    unittest.main()
