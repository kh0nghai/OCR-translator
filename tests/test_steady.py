"""Khung dịch phải đứng im khi chữ đứng im, và vẫn bám theo khi chữ thật sự di chuyển."""
import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image

from app import OcrWorker, _has_letters, _track
from ocr_engine import Block, Line
from tests.corpus import IMAGES
from tests.test_paddle import OCR, WHY


def block(x, y=100, h=20, em=22, w=200):
    b = Block([Line("Finch Staff", x, y, w, h, [em])])
    b.bg, b.fg = "#1b1b5e", "#ffffff"
    return b


def follow(positions, step=0.4, **kw):
    """Cho một khung đi qua các vị trí đo được; trả về vị trí khung sau mỗi lần quét."""
    prev = block(positions[0])
    prev.uid, out = 1, [prev.bbox[0]]
    for i, x in enumerate(positions[1:], 1):
        b = block(x, **kw)
        _track(b, prev, i * step)
        out.append(b.bbox[0])
        prev = b
    return out, prev


class TrackTests(unittest.TestCase):
    def test_small_wobble_does_not_move_the_box(self):
        out, last = follow([100, 104, 98, 102, 105, 97, 101])
        self.assertEqual(set(out), {100})
        self.assertEqual((last.vx, last.vy), (0, 0))

    def test_wobble_keeps_font_size(self):
        _, last = follow([100, 103, 99], em=26, h=23)
        self.assertEqual(last.font_px, 22)

    def test_real_move_is_followed(self):
        out, last = follow([100, 160, 220, 280])
        self.assertEqual(out, [100, 160, 220, 280])
        self.assertGreater(last.vx, 0)

    def test_slow_drift_is_followed_eventually(self):
        out, _ = follow([100 + 3 * i for i in range(20)])
        self.assertLess(abs(out[-1] - 157), 9)

    def test_box_rests_after_the_text_stops(self):
        out, last = follow([100, 160, 220, 280, 283, 278, 282, 279])
        self.assertEqual(last.vx, 0)
        self.assertEqual(len(set(out[5:])), 1)


class PartialToFinalTests(unittest.TestCase):
    def test_box_stays_put_when_final_translation_replaces_the_draft(self):
        w = OcrWorker.__new__(OcrWorker)
        w.pending, w.force_ocr, w.track_until, w.last_partial = [], False, 0.0, 0.0
        w.translator = SimpleNamespace(offline=SimpleNamespace(translate=None))
        w._cached = lambda *a: True
        w._translate_blocks = lambda blks, *a, **k: ["Gậy chim sẻ"] * len(blks)
        w.app = SimpleNamespace(cfg={"progressive": False})
        draft = block(100)
        draft.uid, draft.partial = 7, True
        blocks, trans = w._match([block(104, y=97, em=26)], [draft], ["Gậy"], "en", "vi", 0.4)
        self.assertEqual((blocks[0].uid, blocks[0].bbox, blocks[0].font_px), (7, draft.bbox, 22))
        self.assertEqual(trans, ["Gậy chim sẻ"])


if OCR:
    import ocr_paddle


@unittest.skipIf(OCR is None, f"không có GPU phù hợp: {WHY}")
class MovingBackgroundTests(unittest.TestCase):
    """Tooltip trong suốt, cảnh phía sau trôi liên tục (Terraria)."""

    TOOLTIP = ["Finch Staff", "11 summon damage", "Uses 10 mana", "Summons a baby finch to fight for you",
               "Research 1 more to unlock duplication"]

    @classmethod
    def setUpClass(cls):
        base = np.asarray(Image.open(IMAGES / "terraria_finch.png").convert("RGB")).astype(np.int16)
        h, w = base.shape[:2]
        noise = np.random.default_rng(0).integers(0, 255, (40, 80), np.uint8)
        drift = np.asarray(Image.fromarray(noise).resize((w * 2, h), Image.BICUBIC)).astype(np.int16) - 128
        worker = OcrWorker.__new__(OcrWorker)
        worker.pending, worker.force_ocr, worker.track_until, worker.last_partial = [], False, 0.0, 0.0
        worker.translator = SimpleNamespace(offline=SimpleNamespace(translate=None))
        worker._cached = lambda *a: True
        worker._translate_blocks = lambda blks, *a, **k: [b.text for b in blks]
        worker.app = type("App", (), {"cfg": {"progressive": False}})()
        OCR._seen.clear()  # bộ đọc dùng chung: chữ nhớ từ test khác làm lệch mốc so sánh
        OCR._shown.clear()
        cls.scans, blocks, trans, cls.reads = [], [], [], []
        # đồng hồ giả: dòng đọc chắc được nghỉ theo giây, máy nhanh hay chậm cũng phải ra cùng kết quả
        clock = [1000.0]
        cls.enterClassContext(mock.patch.object(ocr_paddle, "time", SimpleNamespace(
            monotonic=lambda: clock[0], perf_counter=time.perf_counter, sleep=time.sleep)))
        for i in range(8):
            frame = np.clip(base + drift[:, i * 47:i * 47 + w, None] * 0.22, 0, 255).astype(np.uint8)
            clock[0] += 0.4
            before = OCR.lines_read
            new = [b for b in asyncio.run(OCR.recognize(np.ascontiguousarray(frame[:, :, ::-1]))) if _has_letters(b.text)]
            cls.reads.append(OCR.lines_read - before)
            result = worker._match(new, blocks, trans, "en", "vi", i * 0.4)
            if result is not None:
                blocks, trans = result
            cls.scans.append({b.anchor or b.text: (b.uid, b.bbox, round(b.font_px)) for b in blocks})

    def test_tooltip_lines_are_read_whole(self):
        for line in self.TOOLTIP:
            self.assertIn(line, self.scans[-1])

    def test_unchanged_text_is_not_read_again_when_only_the_background_moves(self):
        later = self.reads[2:]
        self.assertLess(sum(later) / len(later), self.reads[0] * 0.2, self.reads)

    def test_buttons_side_by_side_stay_separate(self):
        for scan in self.scans:
            for label in ("Weapons", "Tools", "Blocks", "Walls", "Ammo", "Armor", "Potions", "Misc"):
                self.assertIn(label, scan)

    def test_tooltip_lines_never_shake_or_blink(self):
        for line in self.TOOLTIP:
            with self.subTest(line=line):
                self.assertEqual(len({s.get(line) for s in self.scans[1:]}), 1, [s.get(line) for s in self.scans])


if __name__ == "__main__":
    unittest.main()
