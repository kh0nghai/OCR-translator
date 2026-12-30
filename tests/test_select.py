"""Chọn bộ đọc chữ: máy nào cũng phải mở được app."""
import unittest

import ocr_select
from ocr_engine import WindowsOcr


class Fast:
    startup_ms = 120

    def __init__(self, lang):
        self.lang_tag = lang

    def close(self):
        pass


class Slow(Fast):
    startup_ms = 1500


class Broken(Fast):
    def __init__(self, lang):
        raise RuntimeError("không dùng được GPU (DirectML)")


class SelectTests(unittest.TestCase):
    def pick(self, gpu, choice):
        real, ocr_select._gpu_reader = ocr_select._gpu_reader, lambda: gpu
        try:
            return ocr_select.create_ocr("en-US", choice)
        finally:
            ocr_select._gpu_reader = real

    def test_auto_uses_gpu_when_it_is_fast(self):
        ocr, note = self.pick(Fast, "auto")
        self.assertIsInstance(ocr, Fast)
        self.assertEqual(note, "")

    def test_auto_falls_back_when_gpu_is_missing_or_slow(self):
        for gpu in (Broken, Slow):
            ocr, note = self.pick(gpu, "auto")
            self.assertIsInstance(ocr, WindowsOcr)
            self.assertIn("Windows", note)

    def test_explicit_gpu_keeps_slow_reader_but_still_survives_a_broken_one(self):
        self.assertIsInstance(self.pick(Slow, "gpu")[0], Slow)
        self.assertIsInstance(self.pick(Broken, "gpu")[0], WindowsOcr)

    def test_windows_never_touches_the_gpu(self):
        self.assertIsInstance(self.pick(Broken, "windows")[0], WindowsOcr)


if __name__ == "__main__":
    unittest.main()
