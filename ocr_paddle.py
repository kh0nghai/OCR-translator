"""Đọc chữ bằng PP-OCRv6 trên GPU (DirectML). Chạy offline, mô hình nằm sẵn trong gói rapidocr.

Cùng cách dùng với WindowsOcr trong ocr_engine.py. Mỗi lần quét:
1. tìm vị trí các dòng chữ trên cả ảnh,
2. chỉ đọc những dòng mới hoặc vừa đổi; dòng y như cũ thì dùng lại kết quả đã đọc.
"""
from __future__ import annotations

import logging
import time

import cv2
import numpy as np
from PIL import Image

from ocr_engine import Block, Line, LineFilter, group_lines
from text_fix import fix_text

# GPU phải chuẩn bị lại (~0,3 s) mỗi khi gặp cỡ ảnh lạ -> chỉ dùng vài cỡ cố định, thiếu thì đệm thêm.
DET_WIDTHS, DET_HEIGHTS = (320, 640, 960), (160, 320, 544, 960)
REC_HEIGHT, REC_WIDTHS = 48, (320, 640, 1280, 1920)  # đủ rộng để câu dài không bị ép mất khoảng trắng
REC_BATCH = {320: 4, 640: 2, 1280: 1, 1920: 1}  # dòng dài đọc từng dòng: đỡ ~500 MB bộ nhớ GPU
MIN_SCORE = 0.6
CACHE_SIZE = 400
MARGIN = 12  # px
JUNK_REST = 1.5  # giây: chỗ vừa đọc ra rác (biểu tượng) thì nghỉ bấy lâu mới đọc lại


class _Seen:
    """Một dòng đã đọc: ảnh của nó, chữ đọc được và chỗ thấy lần cuối (toạ độ trên cả vùng quét)."""
    __slots__ = ("thumb", "text", "score", "box", "around", "ink", "read_at")

    def __init__(self, thumb, text, score):
        self.thumb, self.text, self.score = thumb, text, score
        self.box = self.around = self.ink = None
        self.read_at = time.monotonic()

    @property
    def is_junk(self) -> bool:
        return self.score < MIN_SCORE or sum(c.isalnum() for c in self.text) < 2


def _bucket(value: float, sizes: tuple[int, ...]) -> int:
    return next((s for s in sizes if value <= s), sizes[-1])


def _thumb(crop: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    w = max(4, round(crop.shape[1] * 16 / crop.shape[0]))
    return cv2.resize(gray, (w, 16), interpolation=cv2.INTER_AREA).astype(np.int16)


def _around(gray: np.ndarray, box) -> np.ndarray | None:
    """Ảnh xám của khung kèm viền xung quanh (có viền thì chữ dài thêm một ký tự cũng lộ ra)."""
    x0, y0, x1, y1 = box[0] - MARGIN, box[1] - MARGIN, box[2] + MARGIN, box[3] + MARGIN
    if x0 < 0 or y0 < 0 or x1 > gray.shape[1] or y1 > gray.shape[0]:
        return None
    return gray[y0:y1, x0:x1]


def _join_rows(items: list[tuple[str, tuple]]) -> list[tuple[str, tuple]]:
    """Một dòng đôi khi bị tìm thành hai mẩu cạnh nhau ("11 summon" + "damage") -> ghép lại."""
    out: list[tuple[str, tuple]] = []
    for text, (x0, y0, x1, y1) in sorted(items, key=lambda i: i[1][0]):
        h = y1 - y0
        for k, (left, (a0, b0, a1, b1)) in enumerate(out):
            lh = b1 - b0
            same_row = abs((b0 + b1) - (y0 + y1)) / 2 < 0.25 * min(h, lh) and 0.7 < h / lh < 1.43
            # mẩu bị đứt giữa câu bắt đầu bằng chữ thường; các nút cạnh nhau ("Weapons", "Tools") viết hoa
            if same_row and not text[:1].isupper() and -0.4 * h < x0 - a1 < 0.3 * h:
                out[k] = (f"{left} {text}", (a0, min(b0, y0), x1, max(b1, y1)))
                break
        else:
            out.append((text, (x0, y0, x1, y1)))
    return out


def _still_visible(now: np.ndarray, before: np.ndarray) -> bool:
    """Nét chữ cũ còn ở đó không, kể cả khi nền phía sau đã đổi (so hình dạng, không so độ sáng)."""
    return float(cv2.matchTemplate(now, before, cv2.TM_CCOEFF_NORMED)[0, 0]) > 0.75


def _ink(gray: np.ndarray) -> np.ndarray:
    """Tách nét chữ khỏi nền: 1 ở một phía của ngưỡng sáng, 0 ở phía kia."""
    return cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]


def _same_ink(a: np.ndarray, b: np.ndarray) -> bool:
    """Nét chữ y như cũ (dù nền phía sau hay độ sáng đã đổi). Một chữ số đổi, thêm một dấu chấm thì khác."""
    diff = a ^ b
    solid = cv2.erode(diff, np.ones((2, 2), np.uint8))  # bỏ các điểm lẻ ở mép nét chữ
    return not solid.any() and cv2.blur(diff.astype(np.float32), (5, 5)).max() < 0.3


def _same_picture(a: np.ndarray, b: np.ndarray) -> bool:
    """Hai ảnh dòng có như nhau không. So từng ô nhỏ để một ký tự đổi (100 -> 108) cũng nhận ra."""
    if a.shape != b.shape:
        return False
    return cv2.blur(np.abs(a - b).astype(np.float32), (4, 4)).max() < 10


def _content_area(bgr: np.ndarray, margin: int = 24) -> tuple[int, int, int, int]:
    """Bỏ phần viền một màu trống trơn. Một câu lẻ loi giữa màn hình trống làm mô hình tìm dòng bỏ sót,
    cắt sát lại thì thấy. Trả về (0, 0, 0, 0) nếu cả ảnh một màu."""
    h, w = bgr.shape[:2]
    small = np.ascontiguousarray(bgr[::2, ::2])
    edge = np.full_like(small, bgr[0, 0])
    ink = cv2.cvtColor(cv2.absdiff(small, edge), cv2.COLOR_BGR2GRAY) > 12
    rows, cols = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    if not len(rows):
        return 0, 0, 0, 0
    return (max(0, 2 * int(cols[0]) - margin), max(0, 2 * int(rows[0]) - margin),
            min(w, 2 * int(cols[-1]) + 2 + margin), min(h, 2 * int(rows[-1]) + 2 + margin))


class PaddleOcr:
    name = "GPU"

    def __init__(self, lang_tag: str):
        from rapidocr import RapidOCR

        self.lang_tag = lang_tag
        self.skipped: list[tuple[float, float, float, float]] = []
        self.lines_read = 0  # tổng số dòng đã phải đọc (để kiểm tra bộ nhớ dòng)
        self._seen: list[_Seen] = []
        self._shown: list[_Seen] = []  # các dòng của lần quét trước
        logging.getLogger("RapidOCR").setLevel(logging.CRITICAL)
        engine = RapidOCR(params={
            "Global.log_level": "critical", "Global.use_cls": False,
            "EngineConfig.onnxruntime.use_dml": True,
            "Det.limit_type": "max", "Det.limit_side_len": 4096,  # tự co ảnh ở _find_lines
            "Det.box_thresh": 0.3,  # chữ mảnh có điểm khung thấp; khung rác bị chặn ở điểm đọc chữ
            "Rec.rec_batch_num": max(REC_BATCH.values()),
        })
        self._det, self._rec = engine._load_det_model(), engine._load_rec_model()
        providers = self._det.session.session.get_providers()
        if "DmlExecutionProvider" not in providers:
            raise RuntimeError("không dùng được GPU (DirectML)")
        blank = np.full((REC_HEIGHT, 64, 3), 40, np.uint8)
        full = np.zeros((1080, 1920, 3), np.uint8)
        self._detect(full)  # lần đầu GPU phải chuẩn bị nên rất chậm, không tính
        start = time.perf_counter()
        self._detect(full)
        self.startup_ms = (time.perf_counter() - start) * 1000
        for w in REC_WIDTHS:
            self._read_lines([cv2.resize(blank, (w - 8, REC_HEIGHT))])
        self.lines_read = 0

    # ---- bước 1: tìm dòng
    def _find_lines(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        """[(x0, y0, x1, y1)] trên ảnh gốc."""
        left, top, right, bottom = _content_area(bgr)
        if right <= left:
            return []
        part = bgr[top:bottom, left:right]
        return [(x0 + left, y0 + top, x1 + left, y1 + top) for x0, y0, x1, y1 in self._detect(part)]

    def _detect(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        h, w = bgr.shape[:2]
        scale = min(1.0, DET_WIDTHS[-1] / w, DET_HEIGHTS[-1] / h)
        sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
        small = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1 else bgr
        canvas = np.zeros((_bucket(sh, DET_HEIGHTS), _bucket(sw, DET_WIDTHS), 3), np.uint8)
        canvas[:sh, :sw] = small
        # chuẩn hoá ảnh về [-1, 1] (như thư viện làm, nhưng nhanh hơn ~10 lần)
        blob = cv2.dnn.blobFromImage(canvas, 1 / 127.5, mean=(127.5, 127.5, 127.5))
        boxes, _ = self._det.postprocess_op(self._det.session(blob), canvas.shape[:2])
        out = []
        for q in boxes:
            x0, y0 = q.min(axis=0) / scale
            x1, y1 = q.max(axis=0) / scale
            x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(w, int(x1 + 1)), min(h, int(y1 + 1))
            if y1 - y0 >= 6 and x1 - x0 >= 1.15 * (y1 - y0):  # gần vuông là biểu tượng, không phải chữ
                out.append((x0, y0, x1, y1))
        return out

    # ---- bước 2: đọc chữ
    def _read_lines(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        from rapidocr.ch_ppocr_rec import TextRecInput

        out: list[tuple[str, float]] = [("", 0.0)] * len(crops)
        groups: dict[int, list[int]] = {}
        for i, c in enumerate(crops):
            groups.setdefault(_bucket(c.shape[1] * REC_HEIGHT / c.shape[0], REC_WIDTHS), []).append(i)
        for width, idx in groups.items():
            size = REC_BATCH[width]
            for k in range(0, len(idx), size):
                part = idx[k:k + size]
                batch = [np.full((REC_HEIGHT, width, 3), 127, np.uint8) for _ in range(size)]
                for page, i in zip(batch, part):
                    c = crops[i]
                    cw = min(width, max(1, round(c.shape[1] * REC_HEIGHT / c.shape[0])))
                    page[:, :cw] = cv2.resize(c, (cw, REC_HEIGHT), interpolation=cv2.INTER_LINEAR)
                res = self._rec(TextRecInput(img=batch, return_word_box=False))
                for i, text, score in zip(part, res.txts, res.scores):
                    out[i] = (text, float(score))
        self.lines_read += len(crops)
        return out

    def _still_there(self, gray: np.ndarray, box, origin) -> _Seen | None:
        """Dòng cũ ở đúng chỗ này mà hình vẫn y nguyên -> giữ cả chữ lẫn vị trí cũ (khung khỏi rung)."""
        ox, oy = origin
        for s in reversed(self._seen):
            if s.box is None:
                continue
            old = (s.box[0] - ox, s.box[1] - oy, s.box[2] - ox, s.box[3] - oy)
            if max(abs(a - b) for a, b in zip(old, box)) > MARGIN:
                continue
            if s.is_junk and time.monotonic() - s.read_at < JUNK_REST:
                return s
            if s.around is None:
                continue
            now = _around(gray, old)
            if now is not None and _same_ink(_ink(now), s.ink):
                return s
        return None

    async def recognize(self, img: Image.Image, ignore: LineFilter | None = None,
                        origin: tuple[int, int] = (0, 0)) -> list[Block]:
        """origin: góc trên trái của img trong cả vùng quét (khi chỉ quét một phần)."""
        bgr = np.ascontiguousarray(np.asarray(img.convert("RGB"))[:, :, ::-1])
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        ox, oy = origin
        boxes = self._find_lines(bgr)
        known: list[_Seen | None] = [self._still_there(gray, b, origin) for b in boxes]
        boxes = [b if k is None else (k.box[0] - ox, k.box[1] - oy, k.box[2] - ox, k.box[3] - oy)
                 for b, k in zip(boxes, known)]
        crops = [np.ascontiguousarray(bgr[y0:y1, x0:x1]) for x0, y0, x1, y1 in boxes]
        thumbs = [None if k else _thumb(c) for c, k in zip(crops, known)]
        for i, t in enumerate(thumbs):
            if t is not None:
                known[i] = next((s for s in self._seen if _same_picture(s.thumb, t)), None)
        new = [i for i, k in enumerate(known) if k is None]
        for i, (text, score) in zip(new, self._read_lines([crops[i] for i in new]) if new else []):
            known[i] = _Seen(thumbs[i], text, score)
            self._seen.append(known[i])
        for i, (box, k) in enumerate(zip(boxes, known)):
            if thumbs[i] is not None:  # dòng mới hoặc vừa đổi chỗ
                around = _around(gray, box)
                k.box = (box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy)
                k.around = None if around is None else around.copy()
                k.ink = None if around is None else _ink(around)
        # dòng thấy ở lần trước mà lần này bị bỏ sót, nhưng nét chữ vẫn còn đó -> giữ lại, khỏi nháy
        for s in self._shown:
            if s.around is None or any(s is k for k in known):
                continue
            old = (s.box[0] - ox, s.box[1] - oy, s.box[2] - ox, s.box[3] - oy)
            if any(old[0] < b[2] and b[0] < old[2] and old[1] < b[3] and b[1] < old[3] for b in boxes):
                continue
            now = _around(gray, old)
            if now is not None and _still_visible(now, s.around):
                boxes.append(old)
                known.append(s)
        self._shown = list(known)

        # giữ những dòng đang thấy ở cuối danh sách, bỏ bớt dòng cũ nhất
        used = {id(k) for k in known}
        self._seen = ([s for s in self._seen if id(s) not in used] + [s for s in self._seen if id(s) in used])[-CACHE_SIZE:]

        english = self.lang_tag.lower().startswith("en")
        rows = [(k.text.strip(), box) for box, k in zip(boxes, known) if k.text.strip() and k.score >= MIN_SCORE]
        if english:  # hình vẽ bị đọc thành chữ Hán
            rows = [(t, box) for t, box in rows if not any(ord(c) > 0x2E80 for c in t)]
        lines, skipped = [], []
        for text, (x0, y0, x1, y1) in _join_rows(rows):
            if english:
                text = fix_text(text)
            if ignore and ignore.skip(text):
                skipped.append((x0, y0, x1, y1))
                continue
            lines.append(_line(text, x0, y0, x1, y1))
        self.skipped = skipped
        return group_lines(lines)

    def close(self) -> None:
        self._det = self._rec = None
        self._seen.clear()
        self._shown.clear()


def _line(text: str, x0: int, y0: int, x1: int, y1: int) -> Line:
    """Khung tìm được rộng hơn nét chữ thật -> thu lại cho sát chữ."""
    h = y1 - y0
    pad = 0.14 * h
    return Line(text, x0 + pad, y0 + pad, max(1, x1 - x0 - 2 * pad), h - 2 * pad, [0.75 * h])
