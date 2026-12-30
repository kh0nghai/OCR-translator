"""Đọc chữ bằng PP-OCRv6 trên GPU (DirectML). Chạy offline, mô hình nằm sẵn trong gói rapidocr.

Cùng cách dùng với WindowsOcr trong ocr_engine.py. Mỗi lần quét:
1. tìm vị trí các dòng chữ trên cả ảnh,
2. chỉ đọc những dòng mới hoặc vừa đổi; dòng y như cũ thì dùng lại kết quả đã đọc.
"""
from __future__ import annotations

import time
from importlib.util import find_spec
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from ocr_engine import Block, Line, LineFilter, group_lines
from text_fix import fix_text

# GPU phải chuẩn bị lại (~0,3 s) mỗi khi gặp cỡ ảnh lạ -> chỉ dùng vài cỡ cố định, thiếu thì đệm thêm.
DET_WIDTHS, DET_HEIGHTS = (320, 640, 960), (160, 320, 544, 960)
KEEP_SIZES = 5  # số cỡ giữ sẵn trên GPU cho mỗi mô hình (mỗi cỡ ~80 MB)
REC_HEIGHT, REC_WIDTHS = 48, (320, 640, 1280, 1920)  # đủ rộng để câu dài không bị ép mất khoảng trắng
SHORT, GROUP = REC_WIDTHS[0], 4  # chỉ dòng ngắn gom 4 dòng/lượt mới lợi; dòng dài đọc lẻ
DET_THRESH, BOX_THRESH = 0.3, 0.3  # chữ mảnh có điểm khung thấp; khung rác bị chặn ở điểm đọc chữ
UNCLIP = 1.6  # mô hình chỉ tô phần lõi dòng chữ -> nới khung ra theo tỉ lệ này
MIN_SCORE = 0.6
CACHE_SIZE = 400
MARGIN = 12  # px
SURE_REST = 1.0  # giây: chữ trên cảnh động đã đọc 2 lần ra như nhau thì nghỉ bấy lâu mới đọc lại
JUNK_REST = 1.5  # giây: chỗ vừa đọc ra rác (biểu tượng) thì nghỉ bấy lâu mới đọc lại

cv2.setNumThreads(2)  # mặc định chiếm mọi nhân CPU, giành với game


class _Model:
    """Một mô hình trên GPU, mỗi cỡ ảnh đầu vào một phiên riêng.

    - Cỡ cố định thì GPU nhận trọn mô hình một lần; cỡ tự do thì CPU phải gửi từng lớp (chậm hơn 2 lần).
    - onnxruntime chờ GPU bằng cách quay vòng, đốt trọn một nhân CPU. Nên ở đây gửi việc xong thì ngủ gần
      hết thời gian dự kiến rồi mới lấy kết quả: cùng tốc độ mà CPU còn 1/6."""

    def __init__(self, filename: str, free_axes: tuple[int, ...]):
        # không import rapidocr: chỉ cần file mô hình của nó, còn gói đó kéo theo nhiều thư viện nặng
        self.path = Path(find_spec("rapidocr").origin).parent / "models" / filename
        self.free_axes = free_axes
        self.busy = 0.0  # tổng số giây đã chiếm GPU
        self.sessions: dict[tuple, list] = {}  # cỡ -> [phiên, thời gian ngủ, thời gian lấy kết quả nhanh nhất]

    def _open(self, shape: tuple[int, ...]) -> list:
        opts = ort.SessionOptions()
        opts.log_severity_level = 4
        opts.enable_cpu_mem_arena = False
        opts.intra_op_num_threads = 1
        opts.add_session_config_entry("ep.dml.disable_memory_arena", "1")  # khỏi giữ sẵn ~280 MB bộ nhớ GPU
        for i, axis in enumerate(self.free_axes):
            opts.add_free_dimension_override_by_name(f"DynamicDimension.{i}", shape[axis])
        session = ort.InferenceSession(str(self.path), opts, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
        if session.get_providers()[0] != "DmlExecutionProvider":
            raise RuntimeError("không dùng được GPU (DirectML)")
        slot = [session, 0.0, 0.0]
        blank = np.zeros(shape, np.float32)
        self._run(slot, blank)  # lần đầu GPU phải chuẩn bị nên rất chậm, không tính
        start = time.perf_counter()
        self._run(slot, blank)
        slot[1] = time.perf_counter() - start + 0.05
        slot[2] = self._run(slot, blank)[1]  # GPU chắc chắn đã xong: đây là riêng thời gian chép kết quả
        slot[1] = max(0.0, slot[1] - 0.06)
        return slot

    @staticmethod
    def _run(slot: list, x: np.ndarray) -> tuple[np.ndarray, float]:
        session, nap, _ = slot
        io = session.io_binding()
        io.bind_cpu_input(session.get_inputs()[0].name, x)
        io.bind_output(session.get_outputs()[0].name, "dml", 0)
        session.run_with_iobinding(io)
        time.sleep(nap)
        start = time.perf_counter()
        out = io.copy_outputs_to_cpu()[0]
        return out, time.perf_counter() - start

    def run(self, x: np.ndarray) -> np.ndarray:
        slot = self.sessions.pop(x.shape, None) or self._open(x.shape)
        self.sessions[x.shape] = slot  # cỡ vừa dùng nằm cuối
        if len(self.sessions) > KEEP_SIZES:
            del self.sessions[next(iter(self.sessions))]
        start = time.perf_counter()
        out, wait = self._run(slot, x)
        self.busy += time.perf_counter() - start
        # chỉnh thời gian ngủ theo tải GPU hiện tại, nhắm dậy sớm hơn GPU khoảng 2 ms
        early = wait - slot[2]
        slot[1] = slot[1] * 0.9 if early < 0.0007 else max(0.0, slot[1] + 0.5 * (early - 0.002))
        return out

    def metadata(self, key: str) -> str:
        return next(iter(self.sessions.values()))[0].get_modelmeta().custom_metadata_map[key]


class _Seen:
    """Một dòng đã đọc: ảnh của nó, chữ đọc được và chỗ thấy lần cuối (toạ độ trên cả vùng quét)."""
    __slots__ = ("thumb", "text", "score", "box", "around", "ink", "read_at", "sure")

    def __init__(self, thumb, text, score):
        self.thumb, self.text, self.score = thumb, text, score
        self.box = self.around = self.ink = None
        self.read_at = time.monotonic()
        self.sure = False  # lần đọc trước ở đúng chỗ này cũng ra y như vậy

    @property
    def is_junk(self) -> bool:
        return self.score < MIN_SCORE or sum(c.isalnum() for c in self.text) < 2


def _bucket(value: float, sizes: tuple[int, ...]) -> int:
    return next((s for s in sizes if value <= s), sizes[-1])


def _to_blob(images: list[np.ndarray]) -> np.ndarray:
    """Chuẩn hoá ảnh BGR về [-1, 1], xếp thành (số ảnh, 3, cao, rộng)."""
    return cv2.dnn.blobFromImages(images, 1 / 127.5, mean=(127.5, 127.5, 127.5))


def _text_boxes(prob: np.ndarray) -> list[tuple[float, float, float, float]]:
    """Bản đồ xác suất "đây là chữ" -> khung thẳng đứng bao từng dòng."""
    mask = cv2.dilate((prob > DET_THRESH).astype(np.uint8), np.ones((2, 2), np.uint8))
    out = []
    for contour in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        center, (w, h), angle = cv2.minAreaRect(contour)
        if min(w, h) < 3:
            continue
        x, y, bw, bh = cv2.boundingRect(contour)
        area = np.zeros((bh, bw), np.uint8)
        cv2.fillPoly(area, [(cv2.boxPoints((center, (w, h), angle)) - (x, y)).astype(np.int32)], 1)
        if cv2.mean(prob[y:y + bh, x:x + bw], area)[0] < BOX_THRESH:
            continue
        grow = 2 * w * h * UNCLIP / (2 * (w + h))
        corners = cv2.boxPoints((center, (w + grow, h + grow), angle)).round()
        out.append((*corners.min(axis=0).tolist(), *corners.max(axis=0).tolist()))
    return out


def _thumb(crop: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    w = max(4, round(crop.shape[1] * 16 / crop.shape[0]))
    return cv2.resize(gray, (w, 16), interpolation=cv2.INTER_AREA).astype(np.int16)


def _near(a, b) -> bool:
    return all(abs(p - q) <= MARGIN for p, q in zip(a, b))


def _around(padded: np.ndarray, box) -> np.ndarray | None:
    """Ảnh xám của khung kèm viền xung quanh (có viền thì chữ dài thêm một ký tự cũng lộ ra).
    padded: ảnh xám đã đệm thêm MARGIN mỗi phía, để dòng sát mép màn hình cũng có viền."""
    x0, y0, x1, y1 = box[0], box[1], box[2] + 2 * MARGIN, box[3] + 2 * MARGIN
    if x0 < 0 or y0 < 0 or x1 > padded.shape[1] or y1 > padded.shape[0]:
        return None
    return padded[y0:y1, x0:x1]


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
    corner = bgr[0, 0].astype(int)

    def ink(part):
        return cv2.inRange(np.ascontiguousarray(part[::2, ::2]), corner - 12, corner + 12) == 0

    if all(ink(p).any() for p in (bgr[:margin], bgr[-margin:], bgr[:, :margin], bgr[:, -margin:])):
        return 0, 0, w, h  # cảnh game thường phủ kín màn hình: khỏi phải soi cả ảnh
    found = ink(bgr)
    rows, cols = np.flatnonzero(found.any(axis=1)), np.flatnonzero(found.any(axis=0))
    if not len(rows):
        return 0, 0, 0, 0
    return (max(0, 2 * int(cols[0]) - margin), max(0, 2 * int(rows[0]) - margin),
            min(w, 2 * int(cols[-1]) + 2 + margin), min(h, 2 * int(rows[-1]) + 2 + margin))


class PaddleOcr:
    def __init__(self, lang_tag: str):
        self.lang_tag = lang_tag
        self.skipped: list[tuple[float, float, float, float]] = []
        self.lines_read = 0  # tổng số dòng đã phải đọc (để kiểm tra bộ nhớ dòng)
        self._seen: list[_Seen] = []
        self._shown: list[_Seen] = []  # các dòng của lần quét trước
        self._det = _Model("PP-OCRv6_det_small.onnx", (0, 2, 3))
        self._rec = _Model("PP-OCRv6_rec_small.onnx", (0, 3))
        full = np.zeros((1080, 1920, 3), np.uint8)
        self._detect(full)
        start = time.perf_counter()
        self._detect(full)
        self.startup_ms = (time.perf_counter() - start) * 1000
        for lines, w in ((GROUP, SHORT), *((1, w) for w in REC_WIDTHS[:3])):  # cỡ 1920 rất hiếm: gặp mới nạp
            self._rec.run(np.zeros((lines, 3, REC_HEIGHT, w), np.float32))
        self._chars = ["", *self._rec.metadata("character").splitlines(), " "]  # 0 = không có chữ

    @property
    def busy(self) -> float:
        return self._det.busy + self._rec.busy

    # ---- bước 1: tìm dòng
    def _find_lines(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        """[(x0, y0, x1, y1)] trên ảnh gốc."""
        left, top, right, bottom = _content_area(bgr)
        if right <= left:
            return []
        part = bgr[top:bottom, left:right]
        return [(x0 + left, y0 + top, x1 + left, y1 + top) for x0, y0, x1, y1 in self._detect(part)]

    @staticmethod
    def _det_input(bgr: np.ndarray) -> tuple[np.ndarray, float]:
        """Thu ảnh vào cỡ nhỏ nhất chứa vừa. Trả về (đầu vào mô hình, tỉ lệ thu nhỏ)."""
        h, w = bgr.shape[:2]
        scale = min(1.0, DET_WIDTHS[-1] / w, DET_HEIGHTS[-1] / h)
        if scale < 1:
            bgr = cv2.resize(bgr, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        h, w = bgr.shape[:2]
        canvas = np.zeros((_bucket(h, DET_HEIGHTS), _bucket(w, DET_WIDTHS), 3), np.uint8)
        canvas[:h, :w] = bgr
        return _to_blob([canvas]), scale

    def _detect(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        h, w = bgr.shape[:2]
        x, scale = self._det_input(bgr)
        out = []
        for box in _text_boxes(self._det.run(x)[0, 0]):
            x0, y0, x1, y1 = (v / scale for v in box)
            x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(w, int(x1 + 1)), min(h, int(y1 + 1))
            if y1 - y0 >= 6 and x1 - x0 >= 1.15 * (y1 - y0):  # gần vuông là biểu tượng, không phải chữ
                out.append((x0, y0, x1, y1))
        return out

    # ---- bước 2: đọc chữ
    def _read_lines(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        out: list[tuple[str, float]] = [("", 0.0)] * len(crops)
        groups: dict[int, list[int]] = {}
        for i, c in enumerate(crops):
            groups.setdefault(_bucket(c.shape[1] * REC_HEIGHT / c.shape[0], REC_WIDTHS), []).append(i)
        for width, idx in groups.items():
            while idx:
                size = GROUP if width == SHORT and len(idx) >= GROUP - 1 else 1
                part, idx = idx[:size], idx[size:]
                batch = [np.full((REC_HEIGHT, width, 3), 127, np.uint8) for _ in range(size)]
                for page, i in zip(batch, part):
                    c = crops[i]
                    cw = min(width, max(1, round(c.shape[1] * REC_HEIGHT / c.shape[0])))
                    page[:, :cw] = cv2.resize(c, (cw, REC_HEIGHT), interpolation=cv2.INTER_LINEAR)
                for i, probs in zip(part, self._rec.run(_to_blob(batch))):
                    out[i] = self._decode(probs)
        self.lines_read += len(crops)
        return out

    def _decode(self, probs: np.ndarray) -> tuple[str, float]:
        """probs: (bước, ký tự). Bỏ các bước trống và ký tự lặp lại của bước liền trước."""
        best = probs.argmax(axis=1)
        keep = np.flatnonzero((best != 0) & (best != np.concatenate(([0], best[:-1]))))
        if not len(keep):
            return "", 0.0
        return "".join(self._chars[c] for c in best[keep]), float(probs[keep, best[keep]].mean())

    def _still_there(self, gray: np.ndarray, box, origin) -> _Seen | None:
        """Dòng cũ ở đúng chỗ này mà hình vẫn y nguyên -> giữ cả chữ lẫn vị trí cũ (khung khỏi rung)."""
        ox, oy = origin
        for s in reversed(self._seen):
            old = (s.box[0] - ox, s.box[1] - oy, s.box[2] - ox, s.box[3] - oy)
            if not _near(old, box):
                continue
            age = time.monotonic() - s.read_at
            if s.is_junk and age < JUNK_REST:
                return s
            now = None if s.around is None else _around(gray, old)
            if now is not None and (_same_ink(_ink(now), s.ink)
                                    or s.sure and age < SURE_REST and _still_visible(now, s.around)):
                return s
        return None

    async def recognize(self, bgr: np.ndarray, ignore: LineFilter | None = None,
                        origin: tuple[int, int] = (0, 0)) -> list[Block]:
        """origin: góc trên trái của ảnh trong cả vùng quét (khi chỉ quét một phần)."""
        gray = cv2.copyMakeBorder(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), *[MARGIN] * 4, cv2.BORDER_REPLICATE)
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
                k.sure = any(s.text == k.text and _near(s.box, k.box) for s in self._shown)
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
