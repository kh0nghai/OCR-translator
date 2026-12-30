"""Bản dịch lỗi đã lưu từ bản cũ phải được làm sạch khi mở app."""
import json
import tempfile
import unittest
from pathlib import Path

import translator


class CacheTests(unittest.TestCase):
    def test_repeated_words_saved_by_older_versions_are_cleaned(self):
        real = translator.CACHE_PATH
        with tempfile.TemporaryDirectory() as d:
            translator.CACHE_PATH = Path(d) / "c.json"
            translator.CACHE_PATH.write_text(json.dumps({
                "QuickMT:vi\tgas": "gas " * 50, "QuickMT:vi\tReport": "Báo cáo báo cáo",
                "vi\tHello there": "Xin chào"}), encoding="utf-8")
            try:
                cache = translator.Translator().cache
            finally:
                translator.CACHE_PATH = real
        self.assertEqual(cache, {"QuickMT:vi\tgas": "gas", "QuickMT:vi\tReport": "Báo cáo",
                                 "vi\tHello there": "Xin chào"})


if __name__ == "__main__":
    unittest.main()
