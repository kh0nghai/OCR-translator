"""App chạy cùng game: không được đốt CPU/GPU quá mức cho phép, dù cảnh động tới đâu."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import app
import translator
from budget import LEVELS, Budget
from ocr_engine import Block, Line, LineFilter
from offline_translator import QuickMtEnVi
from tests.test_light import H, W, ScanCase


@unittest.skipUnless(QuickMtEnVi().ready(), "chưa tải mô hình QuickMT")
class ModelCpuTests(unittest.TestCase):
    def test_translating_does_not_leave_threads_spinning(self):
        """Từng có lỗi: dịch 1 câu mất 68 ms nhưng 3 luồng phụ quay không thêm 0,2 s, tốn 850 ms CPU."""
        m = QuickMtEnVi()
        m.translate(["Warm up"], "en", "vi")
        time.sleep(0.4)
        cpu, busy = time.process_time(), 0.0
        for text in ("11 summon damage", "Cannot be placed", "Summons a baby finch to fight for you"):
            start = time.perf_counter()
            m.translate([text], "en", "vi")
            busy += time.perf_counter() - start
            time.sleep(0.4)
        m.unload()
        self.assertLess(time.process_time() - cpu, 1.5 * busy)


class FakeOffline:
    name, last_model, min_gap = "Offline", "QuickMT", 0.0

    def __init__(self):
        self.asked = []

    def available(self, sl, tl):
        return True

    def pick(self, sl, tl):
        return SimpleNamespace(name="QuickMT")

    def translate(self, texts, sl, tl):
        self.asked += texts
        return ["dịch " + t for t in texts]


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        real = translator.CACHE_PATH
        translator.CACHE_PATH = Path(d.name) / "cache.json"
        self.addCleanup(setattr, translator, "CACHE_PATH", real)
        self.tr = translator.Translator(engine="offline")
        self.tr.offline = FakeOffline()

    def test_a_draft_is_not_translated_a_second_time(self):
        self.assertEqual(self.tr.draft(["Magic Mirror"], "en", "vi"), ["dịch Magic Mirror"])
        self.assertFalse(self.tr.is_cached("Magic Mirror", "en", "vi"))  # chữ có thể còn đang chạy
        self.tr.draft(["Magic Mirror"], "en", "vi")
        self.assertEqual(self.tr.translate_many(["Magic Mirror", "Iron Bow"], "en", "vi"),
                         ["dịch Magic Mirror", "dịch Iron Bow"])
        self.assertEqual(self.tr.offline.asked, ["Magic Mirror", "Iron Bow"])
        self.assertTrue(self.tr.is_cached("Magic Mirror", "en", "vi"))

    def test_cache_file_is_not_rewritten_all_the_time(self):
        writes, save = [], self.tr.save
        self.tr.save = lambda: writes.append(1) or save()
        for i in range(100):
            self.tr.translate_many([f"Item {chr(65 + i % 26)}{chr(65 + i // 26)}"], "en", "vi")
        self.assertLessEqual(len(writes), 1)


class NothingToTranslateTests(unittest.TestCase):
    def test_numbers_with_units_links_and_vietnamese_are_skipped(self):
        f = LineFilter(target="vi")
        for t in ("0.1 MB/s", "4.9 MB", "295.2 MB 34.9 MB/s", "0 Mbps", "5:19 PM", "+15%", "29.4%",
                  "https://www.youtube.com/watch?v=Llj0ASTxzrQ", "@typingissage", "Đăng ký", "Đăngký",
                  "Cài đặt đồ hoạ", "1.030 bình luận"):
            self.assertTrue(f.skip(t), t)

    def test_game_text_is_kept(self):
        f = LineFilter(target="vi")
        for t in ("5 melee damage", "+20% Melee Resist", "40% pickaxe power", "Restores 100 life", "-2s Parry Cooldown",
                  "Equinoxe Door", "Café Müller", "Press E", "Visit www.terraria.org for news", "Lv 5", "Win", "10 mana"):
            self.assertFalse(f.skip(t), t)
        self.assertFalse(LineFilter(target="ja").skip("Đăng ký"))


class BudgetTests(unittest.TestCase):
    def play(self, level, cpu, gpu, seconds=60.0, quiet=0.0):
        """Quét liên tục, mỗi lần tốn `cpu` và `gpu` giây. Trả về (số lần quét, các lần nghỉ)."""
        clock = SimpleNamespace(now=100.0, cpu=5.0, gpu=0.0)
        b = Budget(clock=lambda: clock.now, cpu=lambda: clock.cpu, cores=8)
        b.pause(level, clock.gpu)
        clock.now += quiet
        b.pause(level, clock.gpu)
        waits, end = [], clock.now + seconds
        while clock.now < end:
            clock.now += max(cpu, gpu)
            clock.cpu += cpu
            clock.gpu += gpu
            waits.append(b.pause(level, clock.gpu))
            clock.now += waits[-1]
        return len(waits), waits

    def test_long_run_stays_under_the_limits(self):
        for level in ("light", "balanced"):
            cpu_limit, gpu_limit = LEVELS[level]
            for cpu, gpu in ((0.06, 0.09), (0.3, 0.02), (0.02, 0.04)):
                with self.subTest(level=level, cpu=cpu, gpu=gpu):
                    n, _ = self.play(level, cpu, gpu)
                    self.assertLessEqual(n * cpu / (60 * 8), cpu_limit * 1.1)
                    self.assertLessEqual(n * gpu / 60, gpu_limit * 1.1)

    def test_after_a_quiet_moment_a_popup_is_handled_at_once(self):
        _, waits = self.play("light", 0.06, 0.09, seconds=3, quiet=10)
        self.assertEqual(waits[:2], [0, 0])

    def test_never_sleeps_too_long_and_fast_never_sleeps(self):
        self.assertLessEqual(max(self.play("light", 3.0, 3.0)[1]), Budget.MAX_WAIT)
        self.assertEqual(max(self.play("fast", 0.3, 0.3)[1]), 0)


class BusySceneTests(ScanCase):
    """Cảnh động liên tục, mỗi lần đọc chữ chiếm GPU 90 ms."""
    def test_scans_are_spread_out(self):
        rng = np.random.default_rng(0)
        self.screen.grab = lambda box: SimpleNamespace(
            size=(W, H), raw=bytearray(rng.integers(0, 255, (H, W, 4), np.uint8).tobytes()))
        self.reader.busy = 0.0
        real, xs = self.reader.recognize, iter(range(20, 10_000, 9))

        async def recognize(img, ignore=None, origin=(0, 0)):
            await real(img)
            self.reader.busy += 0.09
            return [Block([Line("Finch Staff", next(xs) % 150, 20, 100, 20, [20])])]  # chữ trôi liên tục
        self.reader.recognize = recognize
        self.worker.app.cfg["load"] = "light"
        time.sleep(3)
        before = self.reader.scans
        time.sleep(4)
        self.assertLessEqual(self.reader.scans - before, 6)
        self.assertGreaterEqual(self.reader.scans - before, 3)


class SettingTests(unittest.TestCase):
    def test_broken_level_falls_back_to_light(self):
        real = app.CONFIG_PATH
        self.addCleanup(setattr, app, "CONFIG_PATH", real)
        with tempfile.TemporaryDirectory() as d:
            app.CONFIG_PATH = Path(d) / "c.json"
            for saved, want in (("fast", "fast"), ("siêu nhanh", "light"), (["x"], "light")):
                app.CONFIG_PATH.write_text(json.dumps({"load": saved}), encoding="utf-8")
                a = app.App.__new__(app.App)
                a.ocr_langs = ["en-US"]
                a.cfg = dict(app.DEFAULT_COLORS, region=None, ocr_lang="en-US", hotkeys={}, load="light")
                a._load_config()
                self.assertEqual(a.cfg["load"], want)


if __name__ == "__main__":
    unittest.main()
