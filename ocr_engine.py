"""OCR dùng engine có sẵn của Windows (Windows.Media.Ocr) qua pywinrt."""
from __future__ import annotations

import re
import string
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

from text_fix import fix_words, has_english_word, is_english_word


@dataclass
class Line:
    text: str
    x: float
    y: float
    w: float
    h: float
    ems: list[float] = field(default_factory=list)  # cỡ font ước lượng của từng từ trong dòng

    @property
    def first_word_w(self) -> float:
        """Bề rộng ước lượng của từ đầu dòng."""
        return self.w * len(self.text.split()[0]) / len(self.text) if self.text.strip() else 0.0


@dataclass
class Block:
    """Một đoạn chữ gồm nhiều dòng liền nhau (dịch cả đoạn cho đúng ngữ cảnh)."""
    lines: list[Line]
    column_w: int = 0      # bề ngang cột chữ chứa khung này (tooltip, menu); 0 = không rõ
    centered: bool = False # các dòng trong cột căn giữa
    bg: str | None = None  # màu nền lấy mẫu từ ảnh gốc, vd "#1e2a38"
    fg: str | None = None  # đen/trắng, tương phản với nền
    ink: str | None = None # màu chữ thật trong game; None = không chắc
    look: tuple | None = None  # màu trung bình của khung lúc lấy màu, để biết khi nào cần lấy lại
    ink_share: float = 0.0  # phần diện tích dòng chữ mang màu `ink` lúc lấy màu
    # Theo dõi chuyển động (để khung dịch bám theo chữ đang di chuyển một cách mượt mà)
    uid: int = 0           # mã cố định của đoạn chữ qua các lần quét
    t: float = 0.0         # thời điểm chụp (time.monotonic)
    vx: float = 0.0        # vận tốc ước lượng, px/giây
    vy: float = 0.0
    partial: bool = False  # đang hiện bản dịch TẠM (chữ còn đang chạy ra)
    anchor: str = ""       # chữ gốc mà bản dịch đang hiện thuộc về (để chữ trôi dần không bị bỏ qua)

    @property
    def text(self) -> str:
        return " ".join(l.text for l in self.lines)

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        x0 = min(l.x for l in self.lines)
        y0 = min(l.y for l in self.lines)
        x1 = max(l.x + l.w for l in self.lines)
        y1 = max(l.y + l.h for l in self.lines)
        return int(x0), int(y0), int(x1 - x0), int(y1 - y0)

    @property
    def line_height(self) -> float:
        return sum(l.h for l in self.lines) / len(self.lines)

    @property
    def font_px(self) -> float:
        """Cỡ font gốc (em, px) của đoạn: trung vị (lệch thấp) cỡ của các từ, để icon lẫn
        trong dòng (trái tim, phím ALT…) không làm ước lượng to ra."""
        ems = sorted(e for ln in self.lines for e in ln.ems) or sorted(ln.h / 0.8 for ln in self.lines)
        return ems[(len(ems) - 1) // 2]


_JUNK_CHARS = set("oO0cCQ•·.,°º")
HUGE_LINE = 40  # px
_BOX_CHARS = set("oO0DQCc")            # hình tròn/ô vuông bo góc hay bị đọc thành các chữ này
_BOX_LOOKALIKES = set("abdegnpquBU")   # ... và thỉnh thoảng lẫn các chữ này


def _is_box_row(t: str) -> bool:
    """Hàng ô túi đồ bị đọc thành chữ: "oooooooobb", "DDDDDDDDDD", "ooaooaoooo"."""
    t = t.strip(string.punctuation + "•·°º")
    boxes = sum(c in _BOX_CHARS for c in t)
    return (len(t) >= 5 and set(t) <= _BOX_CHARS | _BOX_LOOKALIKES
            and boxes >= 0.6 * len(t) and not is_english_word(t))


def _is_junk_word(text: str) -> bool:
    """'Từ' do hình vẽ bị đọc thành chữ: chấm bi, hạt ("oooo", "0000", "OC"), hàng ô túi đồ."""
    t = text.strip()
    if _is_box_row(t):
        return True
    t = t.strip("-_:;|") or t
    return len(t) >= 2 and set(t) <= _JUNK_CHARS and (len(t) >= 3 or t in {"OC", "oc", "Oo", "oO", "00", "oo", "OO", "0o", "o0", "0c", "0C"})


def line_quality(text: str) -> int:
    """Điểm 'giống chữ thật' của một dòng: tổng độ dài các từ trông hợp lệ."""
    score = 0
    for tok in text.split():
        core = tok.strip("\"'“”‘’()[]{}.,!?:;…-")
        letters = sum(c.isalpha() for c in core)
        if len(core) >= 2 and letters / len(core) >= 0.7 and len(set(core.lower())) >= 2 and not _is_junk_word(core):
            score += len(core)
        elif len(core) == 1 and core.isalpha() and core in "IaA":
            score += 1
    return score


def bright_text_mask(img: Image.Image) -> Image.Image | None:
    """Ảnh chỉ giữ điểm ảnh TRẮNG (sáng và gần như không màu) vẽ thành chữ đen trên nền trắng.
    Nền hồng nhạt/chấm bi tuy sáng nhưng có màu nên bị loại. None nếu không có chữ trắng đáng kể."""
    r, g, b = img.convert("RGB").split()
    mn = ImageChops.darker(ImageChops.darker(r, g), b)
    mx = ImageChops.lighter(ImageChops.lighter(r, g), b)
    white = mn.point(lambda v: 255 if v >= 235 else 0)
    gray_ish = ImageChops.subtract(mx, mn).point(lambda v: 255 if v <= 30 else 0)
    mask = ImageChops.multiply(white, gray_ish)
    ratio = mask.histogram()[255] / (img.width * img.height)
    if not 0.0005 <= ratio <= 0.25:  # gần như không có / cả mảng trắng lớn (không phải chữ)
        return None
    return ImageOps.invert(mask)


def _uncovered_ratio(mask: Image.Image, lines: list[Line]) -> float:
    """Tỉ lệ điểm ảnh chữ trắng nằm NGOÀI các dòng lượt 1 đã đọc được."""
    total = mask.histogram()[0]
    if not total:
        return 0.0
    cover = Image.new("L", mask.size, 0)
    d = ImageDraw.Draw(cover)
    for ln in lines:
        d.rectangle((ln.x - 4, ln.y - 4, ln.x + ln.w + 4, ln.y + ln.h + 4), fill=255)
    inside = ImageChops.multiply(ImageOps.invert(mask), cover).histogram()[255]
    return 1 - inside / total


def paragraph_areas(lines: list[Line], size: tuple[int, int]) -> list[tuple[int, int, int, int]]:
    """Các vùng có từ 2 dòng chữ gần nhau trở lên (tooltip, hội thoại), lớn nhất trước."""
    groups: list[list[Line]] = []
    for ln in sorted(lines, key=lambda l: l.y):
        near = next((g for g in groups if ln.y - max(p.y + p.h for p in g) < 3 * ln.h
                     and min(max(p.x + p.w for p in g), ln.x + ln.w) > max(min(p.x for p in g), ln.x)), None)
        if near is None:
            groups.append([ln])
        else:
            near.append(ln)
    areas = []
    for g in groups:
        if len(g) >= 2:
            pad = max(p.h for p in g)
            areas.append((max(0, int(min(p.x for p in g) - pad)), max(0, int(min(p.y for p in g) - pad)),
                          min(size[0], int(max(p.x + p.w for p in g) + pad)),
                          min(size[1], int(max(p.y + p.h for p in g) + pad))))
    return sorted(areas, key=lambda a: -(a[2] - a[0]) * (a[3] - a[1]))


def _overlap(a: Line, b: Line) -> bool:
    ix = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    iy = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return ix > 0 and iy > 0 and ix * iy > 0.3 * min(a.w * a.h, b.w * b.h)


def merge_lines(first: list[Line], second: list[Line]) -> list[Line]:
    """Ghép kết quả 2 lượt OCR: chỗ trùng nhau giữ bản có điểm 'giống chữ thật' cao hơn."""
    result = list(first)
    for ln in second:
        clash = [f for f in result if _overlap(f, ln)]
        if not clash:
            if line_quality(ln.text) >= 2:
                result.append(ln)
        elif line_quality(ln.text) > sum(line_quality(f.text) for f in clash):
            result = [f for f in result if all(f is not c for c in clash)] + [ln]
    return result


def word_em(text: str, h: float) -> float | None:
    """Ước lượng cỡ font (em) từ chiều cao khung của 1 từ. Khung OCR chỉ bao nét chữ thật:
    có chữ thòng xuống (g, p, y…) ≈ 0.94 em; có chữ hoa/chữ cao (T, B, l…) ≈ 0.72 em;
    toàn chữ thấp (a, c, e…) ≈ 0.52 em. Bỏ qua từ quá ngắn (thường là icon bị đọc nhầm)."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 2:
        return None
    if any(c in "gjpqy" for c in text):
        ratio = 0.94
    elif any(c.isupper() or c.isdigit() or c in "bdfhklt" for c in text):
        ratio = 0.72
    else:
        ratio = 0.52
    return h / ratio


def available_languages() -> list[str]:
    return [l.language_tag for l in OcrEngine.available_recognizer_languages]


class WindowsOcr:
    def __init__(self, lang_tag: str):
        self.lang_tag = lang_tag
        self.skipped: list[tuple[float, float, float, float]] = []  # vùng các dòng bị lọc ở lần OCR gần nhất
        self.pass2_off_until = 0.0  # lượt OCR chữ trắng vừa chạy mà vô ích -> tạm tắt (tiết kiệm CPU)
        self.engine = OcrEngine.try_create_from_language(Language(lang_tag))
        if self.engine is None:
            raise RuntimeError(
                f"Windows chưa cài gói OCR cho '{lang_tag}'. "
                "Vào Settings > Time & language > Language để thêm ngôn ngữ."
            )

    async def _read(self, gray: Image.Image, scale: float, ignore, skipped: list) -> tuple[list[Line], bool]:
        """OCR một ảnh xám (đã phóng to). Trả về (các dòng, có gặp chữ rác kiểu chấm bi không)."""
        writer = DataWriter()
        writer.write_bytes(gray.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.GRAY8, gray.width, gray.height
        )
        del writer
        result = await self.engine.recognize_async(bmp)
        bmp.close()

        lines: list[Line] = []
        junk_seen = False
        for ln in result.lines:
            words = list(ln.words)
            # Bỏ "từ" rác do hoa văn nền bị đọc thành chữ (chấm bi -> "oooo", "0000", "OC")
            good = [w for w in words if not _is_junk_word(w.text)]
            if len(good) != len(words):
                junk_seen = True
            if not good:
                continue
            # ký tự lẻ còn sót ở 2 đầu dòng do hoa văn ("… there• 0")
            while len(good) > 2 and good[-1].text in _JUNK_CHARS:
                good.pop()
                junk_seen = True
            while len(good) > 2 and good[0].text in _JUNK_CHARS - {"•", "·"}:
                good.pop(0)
                junk_seen = True
            text = ln.text if len(good) == len(words) else " ".join(w.text for w in good)
            # OCR hay đọc dấu chấm cuối câu thành "•" ("late• Maybe"); "•" đầu dòng thì là gạch đầu dòng thật
            text = text[:1] + re.sub(r"(?<=\w)•", ".", text[1:])
            if self.lang_tag.lower().startswith("en"):
                text = fix_words([(re.sub(r"(?<=\w)•", ".", w.text), w.bounding_rect.x, w.bounding_rect.width)
                                  for w in good])
                height = (max(w.bounding_rect.y + w.bounding_rect.height for w in good)
                          - min(w.bounding_rect.y for w in good)) / scale
                if height >= HUGE_LINE and not has_english_word(text):
                    continue  # chữ to đùng mà không có từ nào -> hình trên giao diện bị đọc nhầm
            rects = [w.bounding_rect for w in good]
            x0 = min(r.x for r in rects)
            y0 = min(r.y for r in rects)
            x1 = max(r.x + r.width for r in rects)
            y1 = max(r.y + r.height for r in rects)
            if ignore and ignore.skip(text):
                # nhớ vị trí dòng bị bỏ qua để bước so ảnh cũng làm ngơ chỗ đó
                skipped.append((x0 / scale, y0 / scale, x1 / scale, y1 / scale))
                continue
            ems = [e for e in (word_em(wd.text, wd.bounding_rect.height / scale) for wd in good) if e]
            lines.append(Line(text, x0 / scale, y0 / scale, (x1 - x0) / scale, (y1 - y0) / scale, ems))
        return lines, junk_seen

    async def _reread_paragraphs(self, gray: Image.Image, lines: list[Line], ignore) -> list[Line]:
        """Quét toàn màn hình hay sót vài dòng trong tooltip -> phóng to đọc lại riêng các vùng có
        chữ nhiều dòng (mỗi vùng ~15 ms) và bù dòng còn thiếu."""
        for x0, y0, x1, y1 in paragraph_areas(lines, gray.size)[:3]:
            crop = gray.crop((x0, y0, x1, y1))
            crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
            found, _ = await self._read(crop, 2.0, ignore, [])
            for ln in found:
                ln.x += x0
                ln.y += y0
            lines = lines + [ln for ln in found if line_quality(ln.text) >= 2
                             and not any(_overlap(ln, have) for have in lines)]
        return lines

    def close(self) -> None:
        """Không giữ gì cần trả lại; có mặt để dùng thay được cho bộ đọc GPU."""

    async def recognize(self, bgr: np.ndarray, ignore: "LineFilter | None" = None,
                        origin: tuple[int, int] = (0, 0)) -> list[Block]:
        img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        # Windows OCR đọc chữ nhỏ kém -> phóng to ảnh nhỏ cho chính xác hơn. Ảnh lớn thì giữ nguyên:
        # đo trên ảnh game thật, phóng to toàn màn hình chậm gấp đôi mà không đúng hơn.
        scale = 2.0 if img.height < 700 and img.width < 1600 else 1.0
        limit = OcrEngine.max_image_dimension
        scale = min(scale, limit / max(img.width, img.height))
        size = (int(img.width * scale), int(img.height * scale))

        def prep(gray: Image.Image) -> Image.Image:
            return gray.resize(size, Image.LANCZOS) if scale != 1.0 else gray

        # Lượt 1: ảnh xám 8-bit (chính xác như ảnh màu nhưng tốn 1/4 RAM và nhanh hơn).
        skipped: list[tuple[float, float, float, float]] = []
        gray = img.convert("L")
        lines, junk = await self._read(prep(gray), scale, ignore, skipped)
        if scale == 1.0:
            lines = await self._reread_paragraphs(gray, lines, ignore)

        # Lượt 2 (chỉ khi cần): ảnh chỉ giữ CHỮ TRẮNG, vẽ lại thành chữ đen nền trắng. Dành cho chữ
        # trắng có viền trên nền sáng/hoa văn (visual novel…), kiểu Windows OCR hay đọc trượt.
        now = time.monotonic()
        if junk or now >= self.pass2_off_until:
            mask = bright_text_mask(img)
            if mask is not None and (junk or _uncovered_ratio(mask, lines) > 0.2):
                lines2, _ = await self._read(prep(mask), scale, ignore, [])
                merged = merge_lines(lines, lines2)
                if not junk and len(merged) == len(lines) and all(a is b for a, b in zip(merged, lines)):
                    # không cải thiện gì (vd chỉ là icon trắng) -> tạm tắt lượt 2 trong 10 giây
                    self.pass2_off_until = now + 10.0
                lines = merged
        self.skipped = skipped
        return group_lines(lines)


class LineFilter:
    """Bỏ qua các dòng không cần dịch, ngay sau OCR (trước khi gom đoạn và dịch).

    - stats: dòng thông số hiệu năng/mạng: "FPS 60", "ping 46ms", "46 ms", "loss 0/0",
      "choke 0/0", và dòng toàn số/mã (vd "3622 11770790 6ad98ee8"). Chỉ bắt khi từ khoá đi
      kèm con số, nên chữ "PING" đứng riêng (phím đánh dấu trong game) vẫn được dịch.
      Cả số kèm đơn vị ("4.9 MB", "5:19 PM"), link, tên tài khoản: dịch ra vẫn y nguyên.
    - target: tiếng đích; là "vi" thì bỏ qua luôn các dòng vốn đã là tiếng Việt.
    - words: từ khoá người dùng tự thêm (cách nhau dấu phẩy), khớp nguyên từ, không phân biệt hoa thường.
    """
    STATS = re.compile(
        r"\b(?:fps|ping|loss|choke|latency|lag|tick(?:rate)?)\s*[:=]?\s*\d"
        r"|\b\d+(?:[.,]\d+)?\s*(?:ms|fps)\b",
        re.IGNORECASE,
    )

    # số kèm đơn vị, giờ, phần trăm ("4.9 MB", "0.1 MB/s 43 Mbps", "5:19 PM"); link và tên tài khoản
    PLAIN = re.compile(
        r"(?:\W*\d[\d.,:]*\s*(?:[KMGT]?i?B(?:/s|ps)?|[KMG]bps|%|[KMG]?Hz|°[CF]|[AP]M|px)(?!\w)\W*)+"
        r"|\S*(?:https?:/|www\.)\S*|@\w+", re.IGNORECASE)
    VIETNAMESE = re.compile(r"[ăđĩũơưẠ-ỹ]", re.IGNORECASE)  # các chữ chỉ tiếng Việt mới có

    def __init__(self, stats: bool = True, words: str = "", target: str = ""):
        self.stats, self.target = stats, target
        kws = [w.strip() for w in words.split(",") if w.strip()]
        self.words = re.compile(
            r"(?<!\w)(?:" + "|".join(re.escape(w) for w in kws) + r")(?!\w)", re.IGNORECASE
        ) if kws else None

    @staticmethod
    def _mostly_code(text: str) -> bool:
        """Dòng phần lớn là số/mã hex (id phiên, toạ độ...) chứ không phải câu chữ."""
        alnum = [c for c in text if c.isalnum()]
        if len(alnum) < 6:
            return False
        letters = sum(c.isalpha() for c in alnum)
        return letters / len(alnum) < 0.35

    def skip(self, text: str) -> bool:
        if self.stats and (self.STATS.search(text) or self._mostly_code(text) or self.PLAIN.fullmatch(text.strip())):
            return True
        if self.target == "vi" and self.VIETNAMESE.search(text):  # đã là tiếng Việt
            return True
        return bool(self.words and self.words.search(text))


_NUMBERS = re.compile(r"\b\d+(?:[.,]\d+)*\b")


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def similar_text(a: str, b: str) -> bool:
    """Coi 2 chuỗi là một nếu chỉ khác vài ký tự do OCR đọc nhầm (l/I, 0/O, rn/m...).
    Riêng các con số phải giống hệt (HP 100 -> HP 99 là thay đổi thật),
    và chữ rất ngắn (< 5 ký tự) phải giống hệt."""
    a, b = _norm(a), _norm(b)
    if a == b:
        return True
    length = (len(a) + len(b)) / 2
    # chỉ so các con số đứng riêng (HP 100, 75 damage); chữ số lẫn trong từ thường là OCR
    # đọc nhầm (shie1ds = shields) nên bỏ qua
    if length < 5 or _NUMBERS.findall(a) != _NUMBERS.findall(b):
        return False
    # Lỗi OCR thường là THAY ký tự (l/I, m/rn) nên độ dài gần như giữ nguyên; thêm cả từ
    # (chữ đang chạy ra, câu dài thêm) là thay đổi thật.
    if abs(len(a) - len(b)) > max(2, 0.05 * length):
        return False
    ratio = SequenceMatcher(None, a, b, autojunk=False).ratio()
    wrong_chars = (1 - ratio) * length
    return wrong_chars <= max(1.5, 0.08 * length) + 1e-6


def sample_colors(bgr: np.ndarray, bbox: tuple[int, int, int, int]) -> tuple[str, str]:
    """Lấy màu nền quanh vùng chữ và chọn màu chữ đen/trắng cho dễ đọc.

    Lấy mẫu ở VIỀN NGOÀI sát khung chữ (không lấy bên trong), vì chữ to/đậm có thể chiếm
    phần lớn diện tích bên trong làm màu nền bị lấy nhầm thành màu chữ."""
    x, y, w, h = bbox
    ring = max(3, min(8, h // 4))
    x0, y0 = max(0, x - ring), max(0, y - ring)
    strips = [bgr[y0:max(0, y), x0:x + w + ring],            # trên
              bgr[y + h:y + h + ring, x0:x + w + ring],      # dưới
              bgr[max(0, y):y + h, x0:max(0, x)],            # trái
              bgr[max(0, y):y + h, x + w:x + w + ring]]      # phải
    pixels = np.concatenate([s.reshape(-1, 3) for s in strips])
    if not len(pixels):  # khung chữ sát mép ảnh -> lấy bên trong
        pixels = bgr[max(0, y):y + h, max(0, x):x + w].reshape(-1, 3)
    pixels = pixels[::len(pixels) // 800 + 1, ::-1]  # vài trăm điểm là đủ biết màu nền
    q = Image.fromarray(np.ascontiguousarray(pixels[None])).quantize(colors=4)
    _, idx = max(q.getcolors())
    r, g, b = q.getpalette()[idx * 3: idx * 3 + 3]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return f"#{r:02x}{g:02x}{b:02x}", ("#000000" if lum > 140 else "#ffffff")


def _bgr(color: str) -> tuple[int, int, int]:
    return int(color[5:7], 16), int(color[3:5], 16), int(color[1:3], 16)


def text_color(bgr: np.ndarray, bbox: tuple[int, int, int, int], bg: str) -> str | None:
    """Màu chữ thật của một dòng trên nền `bg`; None khi không chắc.

    Chữ game hay có viền khác màu. Viền nằm ngoài, ruột chữ nằm trong, nên trong các nhóm màu khác nền
    thì nhóm nằm sâu nhất trong nét là màu chữ."""
    x, y, w, h = bbox
    crop = bgr[max(0, y):max(0, y + h), max(0, x):max(0, x + min(w, 12 * h))]  # chục chữ cái là đủ
    if not crop.size:
        return None
    diff = cv2.absdiff(crop, np.full_like(crop, _bgr(bg))).max(axis=2)
    mask = cv2.threshold(diff, 40, 255, cv2.THRESH_BINARY)[1]
    if not 12 <= cv2.countNonZero(mask) <= 0.8 * mask.size:  # không thấy chữ, hoặc nền là cảnh lộn xộn
        return None
    depth = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    inside = mask > 0
    pixels, depth, diff = crop[inside], depth[inside], diff[inside]
    step = len(pixels) // 1500 + 1
    pixels, depth, diff = pixels[::step].astype(np.float32), depth[::step], diff[::step]
    # khởi tạo theo độ sáng (không ngẫu nhiên) để cùng một ảnh luôn ra cùng một màu
    order = np.argsort(pixels.sum(axis=1), kind="stable")
    group = np.empty((len(pixels), 1), np.int32)
    group[order, 0] = np.arange(len(pixels)) * 3 // len(pixels)
    _, group, centers = cv2.kmeans(pixels, 3, group, (cv2.TERM_CRITERIA_MAX_ITER, 8, 0), 1,
                                   cv2.KMEANS_USE_INITIAL_LABELS)
    group = group[:, 0]
    best, top = 0, -1.0
    for k in range(3):
        mine = group == k
        if mine.mean() < 0.08:  # vài điểm lạc
            continue
        score = depth[mine].mean() + diff[mine].mean() / 255
        if score > top:
            best, top = k, score
    # mép nét bị nhoè lẫn màu nền hoặc màu viền: lấy nửa số điểm khác các màu đó nhất
    pixels = pixels[group == best]
    centers[best] = _bgr(bg)
    pure = np.abs(pixels[:, None] - centers).sum(axis=2).min(axis=1)
    core = pixels[pure >= np.median(pure)]
    b, g, r = np.median(core, axis=0).astype(int)
    return f"#{r:02x}{g:02x}{b:02x}"


def color_share(bgr: np.ndarray, bbox: tuple[int, int, int, int], color: str) -> float:
    """Phần diện tích trong khung có màu gần với `color` (0..1)."""
    x, y, w, h = bbox
    crop = bgr[max(0, y):max(0, y + h), max(0, x):max(0, x + w)]
    if not crop.size:
        return 0.0
    near = cv2.inRange(crop, *(np.clip(np.add(_bgr(color), d), 0, 255).astype(np.uint8) for d in (-48, 48)))
    return cv2.countNonZero(near) / near.size


def _luminance(color: str) -> float:
    b, g, r = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in _bgr(color)))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def readable(color: str, bg: str) -> str:
    """Pha `color` dần về trắng (hoặc đen, nếu nền sáng) tới khi đủ tương phản với nền."""
    back = _luminance(bg) + 0.05
    goal = 255 if 1.05 / back > back / 0.05 else 0
    b, g, r = _bgr(color)
    for i in range(11):
        mixed = "#%02x%02x%02x" % tuple(round(c + (goal - c) * i / 10) for c in (r, g, b))
        lum = _luminance(mixed) + 0.05
        if max(lum, back) / min(lum, back) >= 4.5:
            break
    return mixed


def _line_em(ln: Line) -> float:
    if ln.ems:
        e = sorted(ln.ems)
        return e[(len(e) - 1) // 2]
    return ln.h / 0.72  # dòng toàn số/ký hiệu: cao ≈ chữ hoa


def _letters(text: str) -> int:
    return sum(c.isalpha() for c in text)


_LINKING_WORDS = frozenset("a an the of to in on at by for from with and or but nor as is are was were be your my "
                           "their its his her our this that than then if when while into onto per not no".split())


def _next_word_had_room(prev: Line, cur: Line, widest: float) -> bool:
    """Từ đầu của dòng sau vẫn vừa chỗ ở cuối dòng trước -> game chủ ý xuống dòng."""
    return prev.w + 0.4 * prev.h + cur.first_word_w < 0.97 * widest


def _is_wrapped(prev: Line, cur: Line, column: list[Line], widest: float, is_list: bool) -> bool:
    """`cur` là phần tiếp của câu ở `prev` (bị ngắt vì hết chỗ)? Mặc định là KHÔNG."""
    a, b = prev.text.strip(), cur.text.strip()
    if b[0] in "+-−–—•*·▪►✓" or a.endswith(":") or (":" in a and ":" in b) or _letters(a) < 2 or _letters(b) < 2:
        return False
    long_line = len(a.split()) >= 4
    full = not _next_word_had_room(prev, cur, widest)
    if b[0].islower() and not any(c.isupper() for c in b.split()[0]):  # "tModLoader" là tên, không phải nối câu
        return long_line or (full and not a[0].islower())
    if a.endswith(",") or a.split()[-1] in _LINKING_WORDS:  # chữ thường: "Autosave On" là trạng thái
        return full
    if long_line or not a.isascii():  # chữ Nhật/Trung không có khoảng trắng
        return full and not is_list
    # nhãn ngắn căn giữa bị ngắt làm hai: "Spirit / Shielding"
    centered = abs((prev.x + prev.w / 2) - (cur.x + cur.w / 2)) <= 3 and abs(prev.x - cur.x) >= 1
    close = cur.y - (prev.y + prev.h) < 0.6 * prev.h
    plain = not any(c.isdigit() or c == ":" for c in a + b)
    return len(column) == 2 and centered and close and plain and len(b.split()) <= 3


def _columns(lines: list[Line]) -> list[list[Line]]:
    """Xếp các dòng cùng cỡ chữ, sát nhau theo chiều dọc vào từng cột (tooltip, menu, đoạn văn)."""
    columns: list[list[Line]] = []
    for ln in sorted(lines, key=lambda l: (l.y, l.x)):
        for col in reversed(columns):
            last = col[-1]
            gap = ln.y - (last.y + last.h)
            h = max(last.h, ln.h)
            overlap = min(last.x + last.w, ln.x + ln.w) - max(last.x, ln.x)
            # so cỡ font ước lượng, không so chiều cao thô (có chữ g/p/y thì khung cao hơn)
            same_size = 0.7 < _line_em(ln) / max(_line_em(last), 1) < 1.43
            if -0.3 * h < gap < 0.9 * h and overlap > -0.5 * h and same_size:
                col.append(ln)
                break
        else:
            columns.append([ln])
    return columns


def group_lines(lines: list[Line]) -> list[Block]:
    """Mỗi dòng là một khung riêng; chỉ nối các dòng khi có dấu hiệu rõ là câu bị ngắt."""
    blocks: list[Block] = []
    for col in _columns(lines):
        widest = max(ln.w for ln in col)
        pairs = list(zip(col, col[1:]))
        deliberate = sum(_next_word_had_room(a, b, widest) and not b.text.strip()[:1].islower() for a, b in pairs)
        is_list = deliberate * 2 >= len(pairs) if pairs else False
        here = [Block([col[0]])]
        for prev, cur in pairs:
            if _is_wrapped(prev, cur, col, widest, is_list):
                here[-1].lines.append(cur)
            else:
                here.append(Block([cur]))
        if len(col) >= 3:
            left, right = min(ln.x for ln in col), max(ln.x + ln.w for ln in col)
            middles = [ln.x + ln.w / 2 for ln in col]
            starts = [ln.x for ln in col]
            centered = max(middles) - min(middles) <= 12 and max(starts) - min(starts) > 12
            for b in here:
                b.centered = centered
                if centered or b.bbox[0] - left <= 12:  # dòng lệch hẳn (tiêu đề) thì không tính vào cột
                    b.column_w = int(right - (left if centered else b.bbox[0]))
        blocks += here
    return blocks
