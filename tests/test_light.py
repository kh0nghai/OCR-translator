"""App chạy cùng lúc với game nên phải nhường máy: không làm việc thừa."""
import asyncio
import queue
import time
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

import app
from ocr_engine import Block, Line, sample_colors
from tests.corpus import bgr
from tests.test_paddle import OCR, WHY, screen

W, H = 320, 160


class FakeScreen:
    """Màn hình giả: hiện ảnh `picture`."""
    picture = np.full((H, W, 4), 40, np.uint8)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def grab(self, box):
        return SimpleNamespace(size=(W, H), raw=bytearray(self.picture.tobytes()), bgra=self.picture.tobytes())


class CountingReader:
    lang_tag, skipped = "en-US", []

    def __init__(self):
        self.scans = 0

    async def recognize(self, img, ignore=None, origin=(0, 0)):
        self.scans += 1
        return [Block([Line("Finch Staff", 20, 20, 100, 20, [20])])]

    def close(self):
        pass


class ScanCase(unittest.TestCase):
    """Chạy vòng quét thật với màn hình giả và bộ đọc giả."""
    def setUp(self):
        self.reader, self.screen = CountingReader(), FakeScreen()
        self.real = app.mss, app.create_ocr
        app.mss = SimpleNamespace(MSS=lambda: self.screen)
        app.create_ocr = lambda *a: (self.reader, "")
        cfg = {"region": (0, 0, W, H), "ocr_lang": "en-US", "reader": "auto", "target": "vi", "interval": 200,
               "ignore_stats": True, "ignore_words": "", "progressive": False}
        translator = SimpleNamespace(is_cached=lambda *a: True, translate_many=lambda t, *a: ["Gậy"] * len(t),
                                     status=lambda: "", offline=SimpleNamespace(translate=None))
        self.worker = app.OcrWorker(SimpleNamespace(
            translator=translator, events=queue.Queue(), cfg=cfg, snapshot_config=lambda: dict(cfg)))
        self.worker.start()

    def tearDown(self):
        self.worker.stop_event.set()
        self.worker.join()
        app.mss, app.create_ocr = self.real


class IdleTests(ScanCase):
    def test_frozen_screen_is_read_once_and_a_change_is_still_noticed(self):
        time.sleep(3)
        self.assertEqual(self.reader.scans, 1)
        changed = self.screen.picture.copy()
        changed[60:80, 60:120] = 200
        self.screen.picture = changed
        time.sleep(0.8)
        self.assertGreater(self.reader.scans, 1)

    def test_tiny_changes_are_checked_again_after_a_while(self):
        """Chữ mờ dần rất chậm: từng khung hình khác quá ít để nhận ra, nhưng vẫn phải đọc lại."""
        time.sleep(0.5)
        self.screen.picture = self.screen.picture + 1
        time.sleep(2.5)
        self.assertGreater(self.reader.scans, 1)


    def test_busy_scene_is_not_scanned_more_often_than_needed(self):
        """Cảnh động có mẩu chữ lạ chớp nháy: chữ mới phải đứng yên STABLE_TIME mới dịch nên quét dày hơn là thừa."""
        self.worker.translator.is_cached = lambda *a: False
        rng = np.random.default_rng(0)
        self.screen.grab = lambda box: SimpleNamespace(
            size=(W, H), raw=bytearray(rng.integers(0, 255, (H, W, 4), np.uint8).tobytes()))
        names = iter(f"{a}{b}{a} something {b}{a}" for a in "abcdefgh" for b in "klmnopqrst")

        async def recognize(img, ignore=None, origin=(0, 0)):
            self.reader.scans += 1
            return [Block([Line(next(names), 20, 20, 100, 20, [20])])]
        self.reader.recognize = recognize
        before = self.reader.scans
        time.sleep(2.1)
        self.assertLessEqual(self.reader.scans - before, 7)
        self.assertGreaterEqual(self.reader.scans - before, 4)


class OverlayTests(unittest.TestCase):
    def test_overlay_is_gone_when_there_is_nothing_to_show(self):
        root = app.tk.Tk()
        try:
            root.withdraw()
            overlay = app.OverlayWindow(root)
            line = Block([Line("Finch Staff", 5, 5, 100, 20, [20])])
            overlay.show((0, 0, W, H), [line], ["Gậy"], 1.0, lambda b: ("#000000", "#ffffff"))
            self.assertEqual(overlay.win.state(), "normal")
            overlay.show((0, 0, W, H), [], [], 1.0, None)
            self.assertEqual(overlay.win.state(), "withdrawn")
        finally:
            root.destroy()


class ColorTests(unittest.TestCase):
    def test_background_colour_around_text(self):
        img = np.zeros((100, 300, 3), np.uint8)
        img[:] = (90, 40, 20)  # BGR
        img[40:60, 50:250:3] = 255
        self.assertEqual(sample_colors(img, (50, 40, 200, 20)), ("#14285a", "#ffffff"))

    def test_text_touching_every_edge(self):
        self.assertEqual(sample_colors(np.full((20, 50, 3), 230, np.uint8), (0, 0, 50, 20)), ("#e6e6e6", "#000000"))


@unittest.skipIf(OCR is None, f"không có GPU phù hợp: {WHY}")
class GpuWaitTests(unittest.TestCase):
    def test_waiting_for_the_gpu_does_not_burn_cpu(self):
        img = np.random.default_rng(0).integers(0, 255, (1080, 1920, 3), np.uint8)
        x = OCR._det_input(img)[0]
        for _ in range(8):
            OCR._det.run(x)
        cpu, wall = time.thread_time(), time.perf_counter()
        for _ in range(15):
            OCR._det.run(x)
        self.assertLess(time.thread_time() - cpu, 0.6 * (time.perf_counter() - wall))


@unittest.skipIf(OCR is None, f"không có GPU phù hợp: {WHY}")
class RereadTests(unittest.TestCase):
    """Chữ nằm thẳng trên cảnh game đang chuyển động."""

    def setUp(self):
        self.rng = np.random.default_rng(3)

    def read(self, text):
        scene = cv2.resize(self.rng.integers(0, 60, (30, 60), np.uint8), (1919, 1076), interpolation=cv2.INTER_CUBIC)
        img = np.clip(bgr(screen(text)).astype(int) + scene[:, :, None] - 30, 0, 255).astype(np.uint8)
        return [b.text for b in asyncio.run(OCR.recognize(img))]

    def test_text_at_the_very_edge_is_remembered_too(self):
        img = bgr(screen("Settings", at=(4, 2)))
        img[-30:, -30:] = 200
        asyncio.run(OCR.recognize(img))
        before = OCR.lines_read
        asyncio.run(OCR.recognize(img))
        img[500:600, 500:600] = 90  # chỗ khác trên màn hình thay đổi
        self.assertIn("Settings", [b.text for b in asyncio.run(OCR.recognize(img))])
        self.assertEqual(OCR.lines_read, before)

    def test_new_sentence_in_the_same_place_is_read_at_once(self):
        for _ in range(4):
            self.read("Welcome back, traveler")
        self.assertIn("The bridge is closed.", self.read("The bridge is closed."))

    def test_one_changed_digit_is_noticed_within_a_second(self):
        for _ in range(4):
            self.read("Damage dealt: 100")
        time.sleep(1.05)
        self.assertIn("Damage dealt: 108", self.read("Damage dealt: 108"))


if __name__ == "__main__":
    unittest.main()
