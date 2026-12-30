"""Live Translate OCR - chọn 1 vùng màn hình, tự đọc chữ và hiện bản dịch trực tiếp.

Phím tắt toàn cục mặc định (đổi được trong app):
  Ctrl+Alt+R  chọn vùng
  Ctrl+Alt+T  bắt đầu / dừng
  Ctrl+Alt+H  ẩn / hiện bản dịch

Chạy với tham số --tray để khởi động ẩn dưới khay hệ thống.
"""
from __future__ import annotations

import asyncio
import copy
import ctypes
import itertools
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import winreg
from ctypes import wintypes
from pathlib import Path
from tkinter import colorchooser, messagebox, ttk

# Phải bật DPI-aware trước khi tạo Tk để toạ độ Tk khớp với pixel thật của mss.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()

# numpy mặc định giữ sẵn bộ đệm tính toán cho mọi nhân CPU (~230 MB) mà app không dùng tới.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import cv2
import mss
import numpy as np
import pystray
from PIL import Image, ImageDraw, ImageTk

from budget import LEVELS, Budget
from ocr_engine import (
    Block, LineFilter, available_languages, color_share, readable, sample_colors, similar_text, text_color,
)
from ocr_select import READERS, create_ocr
from translator import RateLimited, Translator, source_code

APP_NAME = "Live Translate OCR"
APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "LiveTranslateOCR"

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

TARGET_LANGS = {
    "Tiếng Việt": "vi", "English": "en", "日本語": "ja", "한국어": "ko",
    "中文(简体)": "zh-CN", "中文(繁體)": "zh-TW", "Français": "fr", "Deutsch": "de",
    "Español": "es", "Русский": "ru", "ไทย": "th",
}
MODES = {"overlay": "Đè lên chữ gốc", "panel": "Khung riêng"}
ENGINES = {"online": "Online (Google, dự phòng offline)", "offline": "Offline (trên máy)"}

LOADS = {"light": "Nhẹ (ưu tiên FPS game)", "balanced": "Cân bằng", "fast": "Nhanh (tốn máy)"}
TEXT_COLORS = {"game": "Giống chữ trong game", "bw": "Đen / trắng", "custom": "Tự chọn"}
DEFAULT_COLORS = {"text_color": "game", "custom_color": "#ffe27a"}

TRANSPARENT = "#ff00fe"
BOX_BG = "#14181e"
BOX_FG = "#ffffff"

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
HOTKEY_ACTIONS = {"region": "Chọn vùng", "toggle": "Bắt đầu / dừng", "hide": "Ẩn / hiện bản dịch"}
DEFAULT_HOTKEYS = {
    "region": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("R"), "label": "Ctrl+Alt+R"},
    "toggle": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("T"), "label": "Ctrl+Alt+T"},
    "hide": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("H"), "label": "Ctrl+Alt+H"},
}


# ---------------------------------------------------------------- Win32 helpers
def root_hwnd(win: tk.Misc) -> int:
    return user32.GetAncestor(win.winfo_id(), 2)  # GA_ROOT


def exclude_from_capture(win: tk.Misc) -> None:
    """Để chính cửa sổ của app không bị chụp vào ảnh OCR (Win10 2004+)."""
    user32.SetWindowDisplayAffinity(root_hwnd(win), 0x11)  # WDA_EXCLUDEFROMCAPTURE


def make_click_through(win: tk.Misc) -> None:
    GWL_EXSTYLE = -20
    WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
    WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
    hwnd = root_hwnd(win)
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd, GWL_EXSTYLE,
        style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
    )


def trim_memory() -> None:
    """Dọn rác Python và trả các trang RAM không dùng tới cho Windows."""
    import gc
    gc.collect()
    kernel32.K32EmptyWorkingSet(wintypes.HANDLE(-1))


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
            user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))


# ---------------------------------------------------------------- chạy cùng Windows
def startup_command() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{APP_DIR / "app.py"}" --tray'


def startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
            return True
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------- icon
def make_icon_image(size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    d.rounded_rectangle((2 * s, 2 * s, 62 * s, 62 * s), radius=14 * s, fill="#1f6feb")
    # khung "vùng chọn" + 2 dòng chữ
    d.rounded_rectangle((13 * s, 15 * s, 51 * s, 49 * s), radius=4 * s, outline="white", width=max(1, int(4 * s)))
    d.rectangle((20 * s, 24 * s, 44 * s, 28 * s), fill="white")
    d.rectangle((20 * s, 35 * s, 36 * s, 39 * s), fill="#9cd1ff")
    return img


# ---------------------------------------------------------------- hotkeys
class HotkeyThread(threading.Thread):
    """Đăng ký phím tắt toàn cục bằng RegisterHotKey; gọi reload() khi người dùng đổi phím."""
    WM_HOTKEY, WM_RELOAD = 0x0312, 0x8001

    def __init__(self, app: "App"):
        super().__init__(daemon=True)
        self.app = app
        self.tid = 0
        self.ready = threading.Event()
        self.ids = {i + 1: name for i, name in enumerate(HOTKEY_ACTIONS)}

    def _register(self) -> None:
        for hid in self.ids:
            user32.UnregisterHotKey(None, hid)
        hotkeys = self.app.snapshot_config()["hotkeys"]
        failed = []
        for hid, name in self.ids.items():
            hk = hotkeys.get(name)
            if hk and not user32.RegisterHotKey(None, hid, hk["mods"] | MOD_NOREPEAT, hk["vk"]):
                failed.append(hk["label"])
        if failed:
            self.app.events.put(("status", "Phím tắt đã bị app khác dùng: " + ", ".join(failed)))

    def run(self) -> None:
        self.tid = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # tạo hàng đợi message
        self._register()
        self.ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_HOTKEY:
                self.app.events.put(("action", self.ids.get(msg.wParam)))
            elif msg.message == self.WM_RELOAD:
                self._register()

    def reload(self) -> None:
        self.ready.wait(2)
        user32.PostThreadMessageW(self.tid, self.WM_RELOAD, 0, 0)


# ---------------------------------------------------------------- worker
def _bbox_close(a: Block, b: Block, tol: int = 2) -> bool:
    return all(abs(p - q) <= tol for p, q in zip(a.bbox, b.bbox))


_uids = itertools.count(1)
_LETTER = re.compile(r"[^\W\d_]")


def _has_letters(text: str) -> bool:
    """Đoạn chỉ gồm số/ký hiệu (0, 0.00%, 12/30, 8s, $1600 bị đọc thành s1600...) thì không cần dịch."""
    return len(_LETTER.findall(text)) >= 2


def _mt_input(seg: str) -> str:
    """Mô hình dịch xử lý chữ IN HOA kém ("UPGRADES FROM:" -> "UPGRADES từ:") -> đổi sang chữ thường
    trước khi dịch, bản dịch sẽ được in hoa lại."""
    if seg.isupper() and len(_LETTER.findall(seg)) >= 4:
        return seg.capitalize()
    return seg


def _same_text(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def _digit_key(text: str) -> str:
    """Bỏ các con số để nhận ra bộ đếm đang chạy: 'FPS 60 ping 46ms' ~ 'FPS 61 ping 47ms'."""
    return re.sub(r"\d+", "#", " ".join(text.lower().split()))


STILL_SPEED = 60        # px/giây: chậm hơn mức này thì coi như đã dừng
TRACK_INTERVAL = 0.08   # giây giữa 2 lần quét khi chữ đang di chuyển (~12 lần/giây)
PARTIAL_INTERVAL = 0.3  # chữ đang chạy: dịch tạm (offline) tối đa mỗi bấy lâu một lần
STABLE_TIME = 0.35      # chữ mới phải giữ nguyên bấy lâu mới dịch (tránh dịch chữ đang chạy)
SCAN_GAP = STABLE_TIME + 0.03  # quét dày hơn mức này cũng chưa dịch được gì thêm (trừ khi đang bám chữ chạy)
IDLE_WATCH = 0.25       # màn hình đứng yên > 3 s: giãn nhịp so ảnh (chụp màn hình tốn ~20 ms/lần)
FULL_EVERY = 0.6        # khi đang bám chữ di chuyển: cứ bấy lâu mới đọc lại TOÀN vùng một lần
WATCH_INTERVAL = 0.12   # giây giữa 2 lần so ảnh khi đang hiện bản dịch
TRACK_HOLD = 1.5        # giữ nhịp quét nhanh thêm bấy lâu sau lần cuối thấy chữ di chuyển


def _track(b: Block, prev: Block, t: float) -> bool:
    """Gắn mã cố định của đoạn cũ cho đoạn mới và ước lượng vận tốc. Trả về True nếu đã di chuyển.

    Mỗi lần quét, vị trí đo được lệch vài pixel dù chữ đứng im (nhất là khi nền phía sau chuyển động).
    Xê dịch nhỏ như vậy thì giữ nguyên vị trí, cỡ chữ và màu cũ để khung không rung."""
    b.uid, b.t = prev.uid, t
    dt = t - prev.t
    dx, dy = b.bbox[0] - prev.bbox[0], b.bbox[1] - prev.bbox[1]
    farthest = max(abs(dx), abs(dy))
    was_moving = bool(prev.vx or prev.vy)
    if farthest <= max(6, 0.35 * prev.line_height) and (not was_moving or farthest < STILL_SPEED * dt):
        b.lines, b.bg, b.fg = prev.lines, prev.bg, prev.fg
        b.ink, b.look, b.ink_share = prev.ink, prev.look, prev.ink_share
        b.centered, b.column_w = prev.centered, prev.column_w
        return False
    if 0 < dt < 1.0:
        nvx = dx / dt if abs(dx) >= 2 else 0.0
        nvy = dy / dt if abs(dy) >= 2 else 0.0
        # làm mượt khi vẫn đi cùng hướng; dừng/đổi hướng thì nhận ngay giá trị mới
        b.vx = (prev.vx + nvx) / 2 if nvx * prev.vx > 0 else nvx
        b.vy = (prev.vy + nvy) / 2 if nvy * prev.vy > 0 else nvy
    return True


def _pixels(shot) -> np.ndarray:
    """Ảnh chụp màn hình -> mảng (cao, rộng, BGRX), không sao chép."""
    w, h = shot.size
    return np.frombuffer(shot.raw, np.uint8).reshape(h, w, 4)


def _differs(gray: np.ndarray, before: np.ndarray, ignored) -> bool:
    """Ảnh có khác lần đọc trước không, bỏ qua chỗ các dòng bị lọc (FPS/ping nhảy số...).

    So ở độ phân giải gốc để nét chữ mảnh không bị nhoè mất."""
    diff = cv2.threshold(cv2.absdiff(gray, before), 24, 255, cv2.THRESH_BINARY)[1]
    for x0, y0, x1, y1 in ignored:
        diff[max(0, int(y0 - 4)):int(y1 + 5), max(0, int(x0 - 6)):int(x1 + 41)] = 0
    return cv2.countNonZero(diff) >= 6


def _far(a: str, b: str, limit: int) -> bool:
    """Hai màu "#rrggbb" có khác nhau rõ (ít nhất `limit` ở một kênh) không."""
    return max(abs(int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) for i in (1, 3, 5)) >= limit


def _paint(b: Block, img: np.ndarray, origin=(0, 0)) -> bool:
    """Lấy màu nền và màu chữ của đoạn từ ảnh chụp (góc trái trên ở `origin`). Trả về True nếu màu đổi.

    Đoạn đã có màu chỉ đổi khi khác hẳn, để khung không nhấp nháy vì nền động hay chữ tự sáng tối nhẹ."""
    ox, oy = origin
    x, y, w, h = b.bbox
    x, y = x - ox, y - oy
    crop = img[max(0, y):max(0, y + h), max(0, x):max(0, x + w)]
    if not crop.size:
        return False
    look = cv2.mean(crop)[:3]
    if b.bg and b.look and max(abs(p - q) for p, q in zip(look, b.look)) < 4:
        return False  # trông vẫn như cũ: khỏi tính lại
    b.look = look
    bg, fg = sample_colors(img, (x, y, w, h))
    line = max(b.lines, key=lambda ln: ln.w)
    box = int(line.x) - ox, int(line.y) - oy, int(line.w), int(line.h)
    changed = False
    if not b.bg or _far(bg, b.bg, 48):
        b.bg, b.fg, changed = bg, fg, True
    if b.ink and color_share(img, box, b.ink) > 0.6 * b.ink_share:
        return changed  # chữ vẫn mang màu cũ, chỉ có nền đổi
    ink = text_color(img, box, bg)
    if ink and (not b.ink or _far(ink, b.ink, 80)):
        b.ink, b.ink_share, changed = ink, color_share(img, box, ink), True
    return changed


def _box_colors(b: Block, match_bg: bool, mode: str, custom: str) -> tuple[str, str]:
    """(màu nền, màu chữ) của khung dịch theo cài đặt."""
    bg, plain = (b.bg, b.fg) if match_bg and b.bg else (BOX_BG, BOX_FG)
    color = {"game": b.ink, "custom": custom}.get(mode)
    return bg, readable(color, bg) if color else plain


class OcrWorker(threading.Thread):
    """Chụp vùng -> phát hiện thay đổi -> OCR -> dịch -> đẩy kết quả về UI."""

    def __init__(self, app: "App"):
        super().__init__(daemon=True)
        self.app = app
        self.stop_event = threading.Event()
        self.translator: Translator = app.translator
        # chữ mới đang chờ đứng yên mới dịch: (chữ, thời điểm thấy lần đầu)
        self.pending: list[tuple[str, float]] = []
        self.force_ocr = False
        self.track_until = 0.0  # đang quét nhanh vì chữ di chuyển
        self.last_partial = 0.0  # lần dịch tạm gần nhất (chữ đang chạy)

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        ocr = reader = None  # reader: lựa chọn bộ đọc đang dùng
        ref_raw = ref_gray = None  # ảnh ở lần OCR gần nhất (nguyên gốc và ảnh xám)
        last_ocr = 0.0
        noisy = False   # ảnh hay đổi nhưng chữ thì không (nền động)
        line_filter, filter_key = None, None
        last_full = 0.0       # lần OCR toàn vùng gần nhất
        last_activity = 0.0   # lần gần nhất thấy màn hình thay đổi
        prev_blocks: list[Block] = []
        prev_trans: list[str] = []
        last_cfg = None
        budget = Budget()

        def rest(ocr) -> float:
            """Số giây phải nghỉ để không dùng quá mức máy cho phép."""
            return budget.pause(self.app.snapshot_config().get("load", "light"), getattr(ocr, "busy", 0.0))

        with mss.MSS() as sct:
            while not self.stop_event.is_set():
                t0 = time.perf_counter()
                cfg = self.app.snapshot_config()
                try:
                    if cfg["region"] is None:
                        raise RuntimeError("Chưa chọn vùng")
                    if ocr is None or (ocr.lang_tag, reader) != (cfg["ocr_lang"], cfg["reader"]):
                        if ocr is not None:
                            ocr.close()
                        self.app.events.put(("status", "Đang nạp bộ đọc chữ..."))
                        ocr, note = create_ocr(cfg["ocr_lang"], cfg["reader"])
                        reader = cfg["reader"]
                        trim_memory()  # trả lại phần RAM chỉ dùng lúc nạp mô hình
                        self.app.events.put(("status", note or "Đang chạy..."))
                    cfg_key = (cfg["region"], cfg["ocr_lang"], cfg["target"])
                    if cfg_key != last_cfg:  # đổi vùng/ngôn ngữ -> làm lại từ đầu
                        ref_raw, prev_blocks, prev_trans, last_cfg = None, [], [], cfg_key
                        self.pending = []

                    fkey = (cfg["ignore_stats"], cfg["ignore_words"], cfg["target"])
                    if fkey != filter_key:
                        line_filter, filter_key = LineFilter(*fkey), fkey
                    x, y, w, h = cfg["region"]
                    src = source_code(cfg["ocr_lang"])

                    # Đang bám chữ di chuyển: chỉ chụp + đọc vùng nhỏ quanh đoạn đang chạy (nhanh hơn
                    # nhiều so với cả vùng lớn); cứ FULL_EVERY giây mới đọc lại toàn vùng một lần.
                    now = time.monotonic()
                    movers = [b for b in prev_blocks if b.vx or b.vy]
                    if movers and now < self.track_until and now - last_full < FULL_EVERY:
                        prev_blocks, prev_trans = self._track_step(
                            sct, loop, ocr, line_filter, cfg, movers, prev_blocks, prev_trans, src, t0)
                        last_activity = now
                        self.stop_event.wait(max(0.01, TRACK_INTERVAL - (time.perf_counter() - t0), rest(ocr)))
                        continue

                    shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
                    t_cap = time.monotonic()
                    # Phát hiện thay đổi: so với ảnh ở lần OCR gần nhất (không phải khung hình
                    # liền trước) để thay đổi từ từ như chữ mờ dần/biến mất vẫn cộng dồn và được
                    # phát hiện. Màn hình đứng yên thì giống hệt từng byte -> khỏi xử lý gì thêm.
                    frozen = shot.raw == ref_raw
                    if not frozen:
                        frame = _pixels(shot)
                        gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
                    changed = not frozen and (ref_raw is None or _differs(gray, ref_gray, ocr.skipped))
                    now = time.monotonic()
                    if changed:
                        last_activity = now
                    else:
                        noisy = False  # màn hình yên lặng -> lần đổi tới là đáng tin
                    by_diff = changed
                    # Lưới an toàn: đang hiện bản dịch thì định kỳ đọc lại, không để bản dịch
                    # dính trên màn hình khi chữ gốc đã mất (thay đổi quá nhẹ nên không nhận ra).
                    if prev_blocks and not frozen and now - last_ocr > 2.0:
                        changed = True
                    # Chữ đang di chuyển: quét liên tục để biết ngay khi nó dừng (khung khỏi trôi quá)
                    if now < self.track_until:
                        changed = True
                    changed = changed or self.force_ocr
                    self.force_ocr = False

                    if changed:
                        if frozen:
                            frame = _pixels(shot)
                        else:
                            ref_raw, ref_gray = shot.raw, gray
                        last_ocr = last_full = time.monotonic()
                        img = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
                        blocks = loop.run_until_complete(ocr.recognize(img, line_filter))
                        blocks = [b for b in blocks if _has_letters(b.text)]
                        result = self._match(blocks, prev_blocks, prev_trans, src, cfg["target"], t_cap)
                        if result is not None:
                            blocks, trans = result
                            for b in blocks:
                                _paint(b, img)
                            prev_blocks, prev_trans = blocks, trans
                            ms = (time.perf_counter() - t0) * 1000
                            self.app.events.put(("result", blocks, trans, ms, self.translator.status()))
                        elif sum(_paint(b, img) for b in prev_blocks):  # chữ y nguyên, chỉ đổi màu (rê chuột)
                            ms = (time.perf_counter() - t0) * 1000
                            self.app.events.put(("result", prev_blocks, prev_trans, ms, self.translator.status()))
                        # ảnh đổi mà chữ không đổi/không xê dịch -> có thể là nền động
                        noisy = by_diff and result is None
                except Exception as e:  # mạng lỗi, dịch vụ giới hạn... -> báo, chờ rồi thử lại
                    self.force_ocr = True
                    self.pending = []
                    self.app.events.put(("error", str(e)))
                    self.stop_event.wait(5 if isinstance(e, RateLimited) else 2)
                    continue
                now = time.monotonic()
                resume = 0.0  # chưa tới lúc này thì chưa cần nhìn lại màn hình
                if now < self.track_until:
                    period = TRACK_INTERVAL
                else:
                    # Nền liên tục đổi (vd video sau chữ đứng yên) mà chữ không xê dịch -> giữ nhịp quét
                    # bình thường, không OCR liên tục.
                    resume = last_ocr + max(SCAN_GAP, cfg["interval"] / 1000 if noisy else 0)
                    period = cfg["interval"] / 1000
                    if prev_blocks:
                        # đang hiện bản dịch: so ảnh thường xuyên để bắt kịp ngay lúc chữ bắt đầu di chuyển/
                        # biến mất (chỉ OCR khi ảnh thật sự đổi); màn hình đứng yên > 3 s thì giãn nhịp
                        period = min(period, IDLE_WATCH if now - last_activity > 3.0 else WATCH_INTERVAL)
                self.stop_event.wait(max(0.01, period - (time.perf_counter() - t0), resume - now, rest(ocr)))
        if ocr is not None:
            ocr.close()  # trả lại bộ nhớ GPU
        loop.close()

    def _track_step(self, sct, loop, ocr, line_filter, cfg, movers, prev_blocks, prev_trans, src, t0):
        """Một nhịp bám chữ di chuyển: chụp + OCR riêng vùng quanh các đoạn đang chạy, các đoạn
        đứng yên ở ngoài vùng đó giữ nguyên. Trả về (prev_blocks, prev_trans) mới."""
        rx, ry, rw, rh = cfg["region"]
        speed = max(max(abs(b.vx), abs(b.vy)) for b in movers)
        m = 40 + speed * 0.25  # lề đủ cho quãng chữ đi được tới lần quét sau
        x0 = min(b.bbox[0] for b in movers) - m
        y0 = min(b.bbox[1] for b in movers) - m
        x1 = max(b.bbox[0] + b.bbox[2] for b in movers) + m
        y1 = max(b.bbox[1] + b.bbox[3] for b in movers) + m

        def hits(bb):
            return bb[0] < x1 and bb[0] + bb[2] > x0 and bb[1] < y1 and bb[1] + bb[3] > y0

        # nới vùng chụp để bao trọn đoạn đứng yên nào bị cắt ngang (đọc nửa chữ sẽ thành chữ "mới")
        for _ in range(3):
            grown = False
            for b in prev_blocks:
                bx, by, bw, bh = b.bbox
                if hits(b.bbox) and (bx < x0 or by < y0 or bx + bw > x1 or by + bh > y1):
                    x0, y0, x1, y1 = min(x0, bx - 4), min(y0, by - 4), max(x1, bx + bw + 4), max(y1, by + bh + 4)
                    grown = True
            if not grown:
                break
        cx0, cy0 = max(0, int(x0)), max(0, int(y0))
        cx1, cy1 = min(rw, int(x1)), min(rh, int(y1))
        if cx1 - cx0 < 8 or cy1 - cy0 < 8:
            return prev_blocks, prev_trans

        shot = sct.grab({"left": rx + cx0, "top": ry + cy0, "width": cx1 - cx0, "height": cy1 - cy0})
        t_cap = time.monotonic()
        crop = cv2.cvtColor(_pixels(shot), cv2.COLOR_BGRA2BGR)
        keep_skipped = ocr.skipped  # vùng các dòng bị lọc là của ảnh toàn vùng -> giữ nguyên
        new = loop.run_until_complete(ocr.recognize(crop, line_filter, origin=(cx0, cy0)))
        ocr.skipped = keep_skipped
        new = [b for b in new if _has_letters(b.text)]
        for b in new:
            for ln in b.lines:
                ln.x += cx0
                ln.y += cy0
        outside = [copy.copy(b) for b in prev_blocks if not hits(b.bbox)]
        # Vùng chụp nhỏ không nhìn thấy chữ mới ở chỗ khác (vd popup vừa hiện) -> giữ nguyên danh
        # sách chờ của chúng, nếu không chúng bị xoá mỗi nhịp và không bao giờ đủ điều kiện để dịch.
        waiting_elsewhere = self.pending
        result = self._match(outside + new, prev_blocks, prev_trans, src, cfg["target"], t_cap)
        seen = {p[0] for p in self.pending}
        self.pending = self.pending + [p for p in waiting_elsewhere if p[0] not in seen]
        if result is None:
            return prev_blocks, prev_trans
        blocks, trans = result
        for b in blocks:
            if any(b is n for n in new):  # chỉ lấy lại màu cho đoạn vừa đọc trong vùng chụp
                _paint(b, crop, (cx0, cy0))
        ms = (time.perf_counter() - t0) * 1000
        self.app.events.put(("result", blocks, trans, ms, self.translator.status()))
        return blocks, trans

    def _cached(self, b: Block, src: str, target: str) -> bool:
        return self.translator.is_cached(_mt_input(b.text), src, target)

    def _translate_blocks(self, blks: list[Block], src: str, target: str, fn=None) -> list[str]:
        """Dịch nhiều đoạn trong 1 lần gọi; đoạn trùng nhau chỉ dịch một lần."""
        if not blks:
            return []
        inputs = [_mt_input(b.text) for b in blks]
        todo = list(dict.fromkeys(inputs))
        done = dict(zip(todo, (fn or self.translator.translate_many)(todo, src, target)))
        return [done[q].upper() if q != b.text else done[q] for b, q in zip(blks, inputs)]

    def _match(self, blocks, prev_blocks, prev_trans, src, target, t_cap=0.0):
        """Ghép đoạn mới với đoạn cũ gần giống (OCR đọc nhầm vài ký tự) để dùng lại bản dịch.
        Chữ mới chỉ được dịch khi đã đứng yên qua 2 lần quét (tránh dịch từng chữ khi
        game hiện chữ chạy -> đỡ tốn request, tránh lỗi 429).
        Trả về (các đoạn cần hiện, bản dịch tương ứng), hoặc None nếu không cần vẽ lại."""
        matches: list[int | None] = []
        used: set[int] = set()
        carry: dict[int, int] = {}  # đoạn mới -> đoạn cũ đang hiện bản dịch TẠM ở cùng chỗ
        for b in blocks:
            # so với chữ đã được dịch (anchor), không so với lần đọc gần nhất: nếu so lần gần nhất
            # thì chữ dài dần vài ký tự mỗi lần sẽ luôn "giống" và bản dịch kẹt ở nửa câu.
            # Đoạn đang hiện bản dịch tạm thì chỉ coi là "giống" khi chữ y hệt.
            m = next((i for i, pb in enumerate(prev_blocks)
                      if i not in used and (_same_text(pb.text, b.text) if pb.partial
                                            else similar_text(pb.anchor or pb.text, b.text))), None)
            if m is None:  # chữ đang chạy dài thêm: vẫn là đoạn tạm cũ nếu bắt đầu ở cùng chỗ
                bx, by = b.bbox[:2]
                m = next((i for i, pb in enumerate(prev_blocks) if i not in used and pb.partial
                          and abs(pb.bbox[0] - bx) < 20 and abs(pb.bbox[1] - by) < 20), None)
            if m is not None:
                used.add(m)
                if prev_blocks[m].partial:
                    # bản dịch tạm chưa phải "đã dịch" -> vẫn đi qua bước chờ đứng yên để dịch chính thức
                    carry[len(matches)] = m
                    matches.append(None)
                    continue
            matches.append(m)

        moved = False
        for b, m in zip(blocks, matches):
            if m is not None:
                moved |= _track(b, prev_blocks[m], t_cap)
                b.anchor = prev_blocks[m].anchor or prev_blocks[m].text
            else:
                b.uid, b.t = next(_uids), t_cap
        for i, m in carry.items():  # giữ nguyên khung đang hiện (khỏi xoá-vẽ lại)
            blocks[i].uid = prev_blocks[m].uid
            if _same_text(blocks[i].text, prev_blocks[m].text):  # chữ không đổi thì khung cũng không nhích
                _track(blocks[i], prev_blocks[m], t_cap)
        if moved:
            self.track_until = time.monotonic() + TRACK_HOLD

        matched = [i for i, m in enumerate(matches) if m is not None]
        nothing_moved = (
            len(matched) + len(carry) == len(prev_blocks)  # không đoạn cũ nào biến mất
            and all(_bbox_close(blocks[i], prev_blocks[matches[i]]) for i in matched)
            # đoạn cũ còn vận tốc mà giờ đứng yên -> vẫn phải báo để khung dừng đúng chỗ
            and not any(pb.vx or pb.vy for pb in prev_blocks)
        )

        # Xét TỪNG đoạn mới: đoạn nào đã giữ nguyên ≥ STABLE_TIME (hoặc đã có trong cache) thì
        # dịch ngay; đoạn nào còn đang đổi (chữ đang chạy, ô FPS/ping nhảy số...) thì chờ riêng,
        # không bắt cả màn hình phải chờ theo.
        now = time.monotonic()
        ready, waiting = [], []
        counters: set[int] = set()
        force = False
        for i, m in enumerate(matches):
            if m is not None:
                continue
            t = blocks[i].text
            if self._cached(blocks[i], src, target):
                ready.append(i)
                continue
            same = next((p for p in self.pending
                         if similar_text(t, p[0]) and abs(len(t) - len(p[0])) <= 1), None)
            if same and now - same[1] >= STABLE_TIME:
                ready.append(i)
                continue
            waiting.append((i, same[1] if same else now))
            # Ép quét lại sớm cho chữ mới hoặc chữ đang chờ đủ thời gian; còn bộ đếm số kiểu
            # "FPS 60 ping 46ms" (cùng khuôn, khác số mỗi lần) thì không ép -> khỏi OCR liên tục.
            counter = not same and any(_digit_key(t) == _digit_key(p[0]) for p in self.pending)
            force |= not counter
            if counter:
                counters.add(i)
        if force:
            self.force_ocr = True
        self.pending = [(blocks[i].text, ts) for i, ts in waiting]

        # Dịch dần: chữ còn đang chạy thì dịch TẠM phần đã hiện bằng mô hình offline (nhanh, không
        # bị giới hạn lượt), không chờ chạy hết câu; khi chữ đứng yên sẽ dịch chính thức thay thế.
        partial_now, tmp = [], {}
        if (waiting and self.app.cfg.get("progressive", True)
                and now - self.last_partial >= PARTIAL_INTERVAL
                and self.translator.offline.available(src, target)):
            partial_now = [i for i, _ in waiting if i not in counters]
            if partial_now:
                self.last_partial = now
                tmp = dict(zip(partial_now, self._translate_blocks(
                    [blocks[i] for i in partial_now], src, target, fn=self.translator.draft)))
        held = {i: prev_trans[m] for i, m in carry.items() if i not in tmp and i not in ready}

        if not ready and not tmp and nothing_moved:
            return None
        fresh = dict(zip(ready, self._translate_blocks([blocks[i] for i in ready], src, target)))
        for i in fresh:
            blocks[i].anchor = blocks[i].text
        for i in list(tmp) + list(held):
            blocks[i].partial = True
        show = [i for i in range(len(blocks))
                if matches[i] is not None or i in fresh or i in tmp or i in held]

        def tr(i):
            if matches[i] is not None:
                return prev_trans[matches[i]]
            return fresh.get(i) or tmp.get(i) or held[i]
        return [blocks[i] for i in show], [tr(i) for i in show]


# ---------------------------------------------------------------- display windows
class _Box:
    """Một khung dịch đang hiện: giữ nguyên qua các lần quét để có thể trượt mượt theo chữ."""
    __slots__ = ("text_id", "rect_id", "key", "x", "y", "tx", "ty", "t", "vx", "vy")


class OverlayWindow:
    """Cửa sổ trong suốt, click xuyên qua, vẽ bản dịch đè đúng vị trí chữ gốc.

    Khi chữ gốc di chuyển, các khung dịch không bị xoá-vẽ lại mà trượt mượt (60 khung/giây)
    tới vị trí mới, và giữa 2 lần quét thì đoán trước vị trí theo vận tốc của chữ."""
    FRAME_MS = 16
    SMOOTH = 0.35          # mỗi khung hình đi được 35% quãng còn lại (~40 ms để bắt kịp)
    MAX_PREDICT = 0.25     # chỉ đoán trước tối đa 0.25 s sau lần quét cuối
    SNAP_DIST = 200        # nhảy xa hơn thế (chữ dịch chỗ khác hẳn) thì đặt thẳng, không trượt

    def __init__(self, root: tk.Tk):
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", TRANSPARENT)
        self.win.configure(bg=TRANSPARENT)
        self.canvas = tk.Canvas(self.win, bg=TRANSPARENT, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.win.update_idletasks()
        make_click_through(self.win)
        exclude_from_capture(self.win)
        self.win.withdraw()
        self.boxes: dict[int, _Box] = {}
        self.region = None
        self.opacity = None
        self.animating = False

    @staticmethod
    def _free_space(x, y, bw, bh, others, region) -> tuple[float, float]:
        """Khoảng trống bên phải và bên dưới đoạn chữ trước khi đụng đoạn chữ khác hoặc mép vùng."""
        _, _, rw, rh = region
        right, below = rw - x - 4, rh - y - 2
        for ox, oy, ow, oh in others:
            if (ox, oy, ow, oh) == (x, y, bw, bh):
                continue
            if oy < y + bh and oy + oh > y and ox >= x + bw - 2:      # cùng hàng, nằm bên phải
                right = min(right, ox - x - 6)
        for ox, oy, ow, oh in others:
            if (ox, oy, ow, oh) == (x, y, bw, bh):
                continue
            if ox < x + max(bw, right) and ox + ow > x and oy >= y + bh - 2:  # nằm bên dưới
                below = min(below, oy - y - 3)
        return max(right, bw), max(below, bh)

    def _fit_text(self, item, text_x, bw, bh, em, free_w, free_h, single_line, column_w=0,
                  centered=False) -> None:
        """Giữ cỡ chữ ngang chữ gốc; khung được nới vào chỗ trống trước (rộng thêm, cao thêm
        khoảng 1 dòng nhưng không lấn sang chữ khác), chỉ khi vẫn tràn mới thu nhỏ dần chữ
        (tối thiểu 70% cỡ gốc)."""
        c = self.canvas
        if single_line and column_w:
            # một dòng trong tooltip/menu: rộng tối đa bằng dòng dài nhất của cột, để không tràn ra ngoài
            widths = [bw, max(bw, column_w if centered else min(free_w, column_w))]
            max_h = max(bh * 1.2, min(free_h, bh + em * 0.5))
        elif single_line:
            # nhãn 1 dòng (Passive, Rebuke…): được kéo rộng nếu bên cạnh còn chỗ trống
            widths = [bw, min(free_w, bw * 1.5), min(free_w, bw * 2.2)]
            max_h = max(bh * 1.2, min(free_h, bh + em * 1.4))
        else:
            # đoạn nhiều dòng: bề ngang đoạn gốc chính là bề ngang khung chứa trong game
            # -> giữ nguyên, không kéo rộng (kéo rộng là tràn ra ngoài tooltip)
            widths = [bw]
            max_h = max(bh * 1.1, min(free_h, bh * 1.3 + em * 0.6))
        widths = sorted({int(max(40, w)) for w in widths})
        floor = max(9, int(em * 0.65))
        for size in range(em, floor - 1, -1):
            for width in widths:
                c.itemconfigure(item, font=("Segoe UI", -size), width=width)
                x0, y0, x1, y1 = c.bbox(item)
                if y1 - y0 <= max_h:
                    return
        # vẫn tràn ở cỡ nhỏ nhất: giữ vậy, để khung dài xuống dưới

    def _create(self, box: _Box, b: Block, text: str, bg: str, fg: str, x: float, y: float,
                others=()) -> None:
        c = self.canvas
        bx, by, bw, bh = b.bbox
        em = max(10, min(96, round(b.font_px)))  # cỡ chữ ngang chữ gốc
        free_w, free_h = self._free_space(bx, by, bw, bh, others, self.region)
        item = c.create_text(x + 2, y, text=text, anchor="nw", fill=fg)
        self._fit_text(item, x + 2, bw - 4, bh, em, free_w - 4, free_h, len(b.lines) == 1, b.column_w, b.centered)
        x0, y0, x1, y1 = c.bbox(item)
        if b.centered:  # menu căn giữa: bản dịch cũng nằm giữa dòng gốc
            c.move(item, bw / 2 - (x1 - x0) / 2 - 2, 0)
            x0, y0, x1, y1 = c.bbox(item)
        rect = c.create_rectangle(min(x, x0) - 3, min(y, y0) - 2, max(x + bw, x1) + 3, max(y + bh, y1) + 2,
                                  fill=bg, outline="")
        c.tag_lower(rect, item)
        box.text_id, box.rect_id, box.x, box.y = item, rect, x, y

    def _delete(self, box: _Box) -> None:
        self.canvas.delete(box.text_id, box.rect_id)

    def _target(self, box: _Box, now: float) -> tuple[float, float]:
        ahead = min(max(now - box.t, 0.0), self.MAX_PREDICT)
        return box.tx + box.vx * ahead, box.ty + box.vy * ahead

    def show(self, region, blocks: list[Block], trans: list[str], opacity: float,
             colors) -> None:
        """`colors(đoạn)` trả về (màu nền, màu chữ) của khung."""
        if region != self.region:
            self.clear()
            self.region = region
            x, y, w, h = region
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        if opacity != self.opacity:
            self.opacity = opacity
            self.win.attributes("-alpha", opacity)

        now = time.monotonic()
        seen = set()
        others = [blk.bbox for blk in blocks]  # để khung dịch không nới lấn sang chữ khác
        for b, t in zip(blocks, trans):
            if _same_text(b.text, t):
                continue  # bản dịch y hệt chữ gốc (tên riêng, FPS/ping...) -> khỏi che
            bx, by, bw, bh = b.bbox
            bg, fg = colors(b)
            if bg.lower() == TRANSPARENT:
                bg = "#ff00fd"
            # chỉ tính lại cỡ chữ khi bản dịch/màu đổi hoặc khung đổi cỡ đáng kể
            key = (t, bg, fg, round(bw / 12), round(bh / 6))
            box = self.boxes.get(b.uid)
            if box is None or box.key != key:
                if box is None:
                    box = _Box()
                    ahead = min(max(now - b.t, 0.0), self.MAX_PREDICT) if b.t else 0.0
                    px, py = bx + b.vx * ahead, by + b.vy * ahead
                else:  # đổi nội dung: vẽ lại tại chỗ đang hiện rồi trượt tiếp
                    self._delete(box)
                    px, py = box.x, box.y
                self._create(box, b, t, bg, fg, px, py, others)
                box.key = key
                self.boxes[b.uid] = box
            box.tx, box.ty, box.t, box.vx, box.vy = bx, by, b.t or now, b.vx, b.vy
            seen.add(b.uid)
        for uid in [u for u in self.boxes if u not in seen]:
            self._delete(self.boxes.pop(uid))

        if not self.boxes:  # không có gì để hiện: bỏ hẳn lớp phủ để Windows vẽ thẳng game lên màn hình
            self.win.withdraw()
            return
        if self.win.state() == "withdrawn":
            self.win.deiconify()
        self.win.lift()
        if not self.animating:
            self.animating = True
            self._tick()

    def _tick(self) -> None:
        """Vòng hoạt ảnh: kéo mỗi khung về vị trí đích (có đoán trước theo vận tốc)."""
        now = time.monotonic()
        busy = False
        c = self.canvas
        for box in self.boxes.values():
            gx, gy = self._target(box, now)
            dx, dy = gx - box.x, gy - box.y
            if abs(dx) > self.SNAP_DIST or abs(dy) > self.SNAP_DIST:
                step_x, step_y = dx, dy
            elif abs(dx) < 0.3 and abs(dy) < 0.3:
                step_x, step_y = dx, dy
            else:
                step_x, step_y = dx * self.SMOOTH, dy * self.SMOOTH
                busy = True
            if step_x or step_y:
                c.move(box.text_id, step_x, step_y)
                c.move(box.rect_id, step_x, step_y)
                box.x += step_x
                box.y += step_y
            if (box.vx or box.vy) and now - box.t < self.MAX_PREDICT:
                busy = True  # còn đang đoán trước theo vận tốc
        if busy and self.boxes:
            self.win.after(self.FRAME_MS, self._tick)
        else:
            self.animating = False

    def clear(self) -> None:
        self.canvas.delete("all")
        self.boxes.clear()

    def hide(self) -> None:
        self.clear()
        self.win.withdraw()


class PanelWindow:
    """Khung bản dịch riêng, kéo/đổi kích thước được, luôn nằm trên cùng."""

    def __init__(self, root: tk.Tk, app: "App"):
        self.app = app
        self.win = tk.Toplevel(root)
        self.win.title("Bản dịch")
        self.win.attributes("-topmost", True)
        self.win.attributes("-toolwindow", True)
        self.win.configure(bg=BOX_BG)
        self.win.protocol("WM_DELETE_WINDOW", self.hide)
        self.text = tk.Text(
            self.win, bg=BOX_BG, fg=BOX_FG, insertbackground=BOX_FG, relief="flat",
            wrap="word", font=("Segoe UI", 13), padx=10, pady=8,
        )
        self.text.tag_configure("orig", foreground="#8a94a3", font=("Segoe UI", 10))
        self.text.pack(fill="both", expand=True)
        self.win.update_idletasks()
        exclude_from_capture(self.win)
        self.win.withdraw()
        self.placed = False

    def show(self, region, blocks: list[Block], trans: list[str], opacity: float, show_orig: bool) -> None:
        if not self.placed and region:
            x, y, w, h = region
            geo = self.app.cfg.get("panel_geometry") or f"{max(w, 420)}x220+{x}+{y + h + 8}"
            self.win.geometry(geo)
            self.placed = True
        self.win.attributes("-alpha", opacity)
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for b, t in zip(blocks, trans):
            if _same_text(b.text, t):
                continue
            if show_orig:
                self.text.insert("end", b.text + "\n", "orig")
            self.text.insert("end", t + "\n\n")
        self.text.configure(state="disabled")
        self.win.deiconify()

    def hide(self) -> None:
        if self.placed:
            self.app.cfg["panel_geometry"] = self.win.geometry()
        self.win.withdraw()


class RegionSelector:
    """Phủ mờ toàn màn hình, kéo chuột để chọn vùng. Esc để huỷ."""

    def __init__(self, root: tk.Tk, on_done):
        self.on_done = on_done
        vx, vy, vw, vh = virtual_screen()
        self.origin = (vx, vy)
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.35)
        self.win.geometry(f"{vw}x{vh}+{vx}+{vy}")
        self.canvas = tk.Canvas(self.win, bg="black", cursor="crosshair", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            vw // 2 - vx, 60, fill="white", font=("Segoe UI", 18),
            text="Kéo chuột để chọn vùng cần dịch  •  Esc để huỷ",
        )
        self.start = None
        self.rect = None
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.win.bind("<Escape>", lambda e: self._finish(None))
        self.win.focus_force()

    def _press(self, e):
        self.start = (e.x, e.y)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#00e5ff", width=2, fill="white")

    def _drag(self, e):
        if self.rect:
            self.canvas.coords(self.rect, *self.start, e.x, e.y)

    def _release(self, e):
        if not self.start:
            return
        x0, y0 = min(self.start[0], e.x), min(self.start[1], e.y)
        x1, y1 = max(self.start[0], e.x), max(self.start[1], e.y)
        if x1 - x0 < 10 or y1 - y0 < 10:
            self._finish(None)
            return
        ox, oy = self.origin
        self._finish((x0 + ox, y0 + oy, x1 - x0, y1 - y0))

    def _finish(self, region):
        self.win.destroy()
        self.on_done(region)


class HotkeyDialog:
    """Hộp thoại đổi phím tắt: bấm vào ô rồi nhấn tổ hợp phím mới."""
    MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}

    def __init__(self, app: "App"):
        self.app = app
        self.values = {k: dict(v) for k, v in app.cfg["hotkeys"].items()}
        self.win = tk.Toplevel(app.root)
        self.win.title("Phím tắt")
        self.win.attributes("-topmost", True)
        self.win.resizable(False, False)
        self.win.transient(app.root)
        f = ttk.Frame(self.win, padding=12)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Bấm vào ô rồi nhấn tổ hợp phím mới (cần Ctrl / Alt / Shift / Win).",
                  foreground="#555").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.vars = {}
        for r, (name, label) in enumerate(HOTKEY_ACTIONS.items(), start=1):
            ttk.Label(f, text=label + ":").grid(row=r, column=0, sticky="w", pady=3, padx=(0, 10))
            var = tk.StringVar(value=self.values[name]["label"])
            e = ttk.Entry(f, textvariable=var, width=22, justify="center")
            e.grid(row=r, column=1, sticky="ew")
            e.bind("<KeyPress>", lambda ev, n=name: self._capture(ev, n))
            self.vars[name] = var
        bf = ttk.Frame(f)
        bf.grid(row=5, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(bf, text="Mặc định", command=self._defaults).pack(side="left", padx=4)
        ttk.Button(bf, text="Huỷ", command=self.win.destroy).pack(side="left", padx=4)
        ttk.Button(bf, text="Lưu", command=self._save).pack(side="left")
        self.win.grab_set()

    @staticmethod
    def _down(vk: int) -> bool:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    def _capture(self, ev, name):
        vk = ev.keycode
        if vk in self.MODIFIER_VKS:
            return "break"
        mods, parts = 0, []
        if self._down(0x11):
            mods |= MOD_CONTROL; parts.append("Ctrl")
        if self._down(0x12):
            mods |= MOD_ALT; parts.append("Alt")
        if self._down(0x10):
            mods |= MOD_SHIFT; parts.append("Shift")
        if self._down(0x5B) or self._down(0x5C):
            mods |= MOD_WIN; parts.append("Win")
        if not mods:
            self.vars[name].set("Cần thêm Ctrl/Alt/Shift/Win")
            return "break"
        if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
            key = chr(vk)
        elif 0x70 <= vk <= 0x87:
            key = f"F{vk - 0x6F}"
        else:
            key = ev.keysym.capitalize()
        label = "+".join(parts + [key])
        self.values[name] = {"mods": mods, "vk": vk, "label": label}
        self.vars[name].set(label)
        return "break"

    def _defaults(self):
        self.values = {k: dict(v) for k, v in DEFAULT_HOTKEYS.items()}
        for name, var in self.vars.items():
            var.set(self.values[name]["label"])

    def _save(self):
        combos = [(v["mods"], v["vk"]) for v in self.values.values()]
        if len(set(combos)) != len(combos):
            messagebox.showwarning("Phím tắt", "Hai chức năng đang dùng trùng một tổ hợp phím.", parent=self.win)
            return
        self.app.set_hotkeys(self.values)
        self.win.destroy()


# ---------------------------------------------------------------- main app
class App:
    def __init__(self, start_in_tray: bool = False):
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self.icon_image = make_icon_image(64)
        self._tk_icon = ImageTk.PhotoImage(self.icon_image)
        self.root.iconphoto(True, self._tk_icon)
        self.events: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.worker: OcrWorker | None = None
        self.hidden = False
        self.last_result = None
        self.tray_notified = False
        self.tray: pystray.Icon | None = None
        self._was_visible = True

        self.ocr_langs = available_languages()
        self.cfg = {
            "region": None, "ocr_lang": "en-US" if "en-US" in self.ocr_langs else self.ocr_langs[0],
            "target": "vi", "mode": "overlay", "interval": 700, "opacity": 1.0,
            "show_orig": False, "panel_geometry": None, "auto_color": True, **DEFAULT_COLORS, "load": "light",
            "ignore_stats": True, "ignore_words": "", "progressive": True, "reader": "auto",
            "close_to_tray": True, "mymemory_email": "", "engine": "online", "offline_unload_minutes": 5,
            "hotkeys": {k: dict(v) for k, v in DEFAULT_HOTKEYS.items()},
        }
        self._load_config()
        self.translator = Translator(self.cfg["mymemory_email"], self.cfg["engine"])
        self.downloading = False

        self._build_ui()
        self.overlay = OverlayWindow(self.root)
        self.panel = PanelWindow(self.root, self)
        self.root.update_idletasks()
        exclude_from_capture(self.root)

        self.hotkeys = HotkeyThread(self)
        self.hotkeys.start()
        self._start_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_unmap)
        if start_in_tray:
            self.root.withdraw()
        self.root.after(10_000, self._memory_tick)
        self.root.after(50, self._poll)

    # ---- config
    def _load_config(self):
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            self.cfg.update({k: v for k, v in data.items() if k in self.cfg})
            if self.cfg["region"]:
                self.cfg["region"] = tuple(self.cfg["region"])
            if self.cfg["ocr_lang"] not in self.ocr_langs:
                self.cfg["ocr_lang"] = self.ocr_langs[0]
            if self.cfg.get("load") not in list(LEVELS):
                self.cfg["load"] = "light"
            if self.cfg["text_color"] not in list(TEXT_COLORS):
                self.cfg["text_color"] = DEFAULT_COLORS["text_color"]
            if not re.fullmatch("#[0-9a-fA-F]{6}", str(self.cfg["custom_color"])):
                self.cfg["custom_color"] = DEFAULT_COLORS["custom_color"]
            hk = {k: dict(v) for k, v in DEFAULT_HOTKEYS.items()}
            hk.update({k: v for k, v in (self.cfg.get("hotkeys") or {}).items() if k in hk})
            self.cfg["hotkeys"] = hk
        except (OSError, ValueError, AttributeError):
            pass

    def _save_config(self):
        try:
            CONFIG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def snapshot_config(self) -> dict:
        with self.lock:
            return dict(self.cfg)

    def _set(self, key, value):
        with self.lock:
            self.cfg[key] = value

    def hk_label(self, name: str) -> str:
        return self.cfg["hotkeys"][name]["label"]

    # ---- UI
    def _build_ui(self):
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        f = ttk.Frame(self.root, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Vùng:").grid(row=0, column=0, sticky="w", pady=3)
        self.region_var = tk.StringVar(value=self._region_text())
        ttk.Label(f, textvariable=self.region_var, width=26).grid(row=0, column=1, sticky="w")
        ttk.Button(f, text="Chọn vùng", command=self.select_region).grid(row=0, column=2, sticky="ew", padx=(6, 0))

        ttk.Label(f, text="Chữ gốc (OCR):").grid(row=1, column=0, sticky="w", pady=3)
        self.ocr_var = tk.StringVar(value=self.cfg["ocr_lang"])
        cb = ttk.Combobox(f, textvariable=self.ocr_var, values=self.ocr_langs, state="readonly", width=24)
        cb.grid(row=1, column=1, columnspan=2, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: (self._set("ocr_lang", self.ocr_var.get()), self._pair_changed()))

        ttk.Label(f, text="Bộ đọc chữ:").grid(row=2, column=0, sticky="w", pady=3)
        self.reader_var = tk.StringVar(value=READERS.get(self.cfg["reader"], READERS["auto"]))
        cb = ttk.Combobox(f, textvariable=self.reader_var, values=list(READERS.values()), state="readonly", width=24)
        cb.grid(row=2, column=1, columnspan=2, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: self._set(
            "reader", next(k for k, v in READERS.items() if v == self.reader_var.get())))

        ttk.Label(f, text="Dịch sang:").grid(row=3, column=0, sticky="w", pady=3)
        names = list(TARGET_LANGS)
        cur = next((n for n, c in TARGET_LANGS.items() if c == self.cfg["target"]), names[0])
        self.target_var = tk.StringVar(value=cur)
        cb = ttk.Combobox(f, textvariable=self.target_var, values=names, state="readonly", width=24)
        cb.grid(row=3, column=1, columnspan=2, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: (self._set("target", TARGET_LANGS[self.target_var.get()]),
                                                     self._pair_changed()))

        ttk.Label(f, text="Dịch bằng:").grid(row=4, column=0, sticky="w", pady=3)
        self.engine_var = tk.StringVar(value=ENGINES[self.cfg["engine"]])
        cb = ttk.Combobox(f, textvariable=self.engine_var, values=list(ENGINES.values()),
                          state="readonly", width=24)
        cb.grid(row=4, column=1, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: self._engine_changed())
        self.model_btn = ttk.Button(f, command=self.download_model)
        self.model_btn.grid(row=4, column=2, sticky="ew", padx=(6, 0))
        self._refresh_model_btn()

        ttk.Label(f, text="Hiển thị:").grid(row=5, column=0, sticky="w", pady=3)
        self.mode_var = tk.StringVar(value=self.cfg["mode"])
        mf = ttk.Frame(f)
        mf.grid(row=5, column=1, columnspan=2, sticky="w")
        for key, label in MODES.items():
            ttk.Radiobutton(mf, text=label, value=key, variable=self.mode_var,
                            command=self._mode_changed).pack(side="left", padx=(0, 10))

        ttk.Label(f, text="Mức dùng máy:").grid(row=6, column=0, sticky="w", pady=3)
        self.load_var = tk.StringVar(value=LOADS[self.cfg["load"]])
        cb = ttk.Combobox(f, textvariable=self.load_var, values=list(LOADS.values()), state="readonly", width=24)
        cb.grid(row=6, column=1, columnspan=2, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: self._set(
            "load", next(k for k, v in LOADS.items() if v == self.load_var.get())))

        ttk.Label(f, text="Chu kỳ (ms):").grid(row=7, column=0, sticky="w", pady=3)
        self.interval_var = tk.IntVar(value=self.cfg["interval"])
        sp = ttk.Spinbox(f, from_=200, to=5000, increment=100, textvariable=self.interval_var, width=8,
                         command=self._interval_changed)
        sp.grid(row=7, column=1, sticky="w")
        sp.bind("<FocusOut>", lambda e: self._interval_changed())

        ttk.Label(f, text="Độ mờ:").grid(row=8, column=0, sticky="w", pady=3)
        self.opacity_var = tk.DoubleVar(value=self.cfg["opacity"])
        ttk.Scale(f, from_=0.4, to=1.0, variable=self.opacity_var,
                  command=lambda v: (self._set("opacity", round(float(v), 2)), self._redraw())
                  ).grid(row=8, column=1, columnspan=2, sticky="ew")

        self.color_var = tk.BooleanVar(value=self.cfg["auto_color"])
        ttk.Checkbutton(f, text="Màu nền giống chữ gốc (chế độ đè)", variable=self.color_var,
                        command=lambda: (self._set("auto_color", self.color_var.get()), self._redraw())
                        ).grid(row=9, column=0, columnspan=3, sticky="w", pady=(3, 0))

        ttk.Label(f, text="Màu chữ dịch:").grid(row=10, column=0, sticky="w", pady=3)
        self.ink_var = tk.StringVar(value=TEXT_COLORS[self.cfg["text_color"]])
        cb = ttk.Combobox(f, textvariable=self.ink_var, values=list(TEXT_COLORS.values()), state="readonly", width=24)
        cb.grid(row=10, column=1, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: self._set_text_color(
            next(k for k, v in TEXT_COLORS.items() if v == self.ink_var.get())))
        self.ink_btn = tk.Button(f, text="Chọn màu...", relief="groove", command=self._pick_color)
        self.ink_btn.grid(row=10, column=2, sticky="ew", padx=(6, 0))
        self._set_text_color(self.cfg["text_color"])

        self.orig_var = tk.BooleanVar(value=self.cfg["show_orig"])
        ttk.Checkbutton(f, text="Hiện cả chữ gốc (khung riêng)", variable=self.orig_var,
                        command=lambda: (self._set("show_orig", self.orig_var.get()), self._redraw())
                        ).grid(row=11, column=0, columnspan=3, sticky="w")

        self.stats_var = tk.BooleanVar(value=self.cfg["ignore_stats"])
        ttk.Checkbutton(f, text="Bỏ qua thông số FPS / ping / ms / mã số", variable=self.stats_var,
                        command=lambda: self._set("ignore_stats", self.stats_var.get())
                        ).grid(row=12, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="Bỏ qua dòng có:").grid(row=13, column=0, sticky="w", pady=3)
        self.words_var = tk.StringVar(value=self.cfg["ignore_words"])
        we = ttk.Entry(f, textvariable=self.words_var)
        we.grid(row=13, column=1, columnspan=2, sticky="ew")
        we.bind("<FocusOut>", lambda e: self._set("ignore_words", self.words_var.get()))
        we.bind("<Return>", lambda e: self._set("ignore_words", self.words_var.get()))

        self.prog_var = tk.BooleanVar(value=self.cfg["progressive"])
        ttk.Checkbutton(f, text="Dịch dần khi chữ đang chạy (cần mô hình offline)", variable=self.prog_var,
                        command=lambda: self._set("progressive", self.prog_var.get())
                        ).grid(row=14, column=0, columnspan=3, sticky="w")

        ttk.Separator(f).grid(row=15, column=0, columnspan=3, sticky="ew", pady=8)

        self.tray_var = tk.BooleanVar(value=self.cfg["close_to_tray"])
        ttk.Checkbutton(f, text="Đóng / thu nhỏ → xuống khay hệ thống", variable=self.tray_var,
                        command=lambda: self._set("close_to_tray", self.tray_var.get())
                        ).grid(row=16, column=0, columnspan=2, sticky="w")
        ttk.Button(f, text="Phím tắt...", command=lambda: HotkeyDialog(self)).grid(
            row=16, column=2, rowspan=2, sticky="nsew", padx=(6, 0))

        self.startup_var = tk.BooleanVar(value=startup_enabled())
        ttk.Checkbutton(f, text="Chạy cùng Windows (ẩn dưới khay)", variable=self.startup_var,
                        command=self._startup_changed).grid(row=17, column=0, columnspan=2, sticky="w")

        self.start_btn = ttk.Button(f, command=self.toggle)
        self.start_btn.grid(row=18, column=0, columnspan=3, sticky="ew", pady=(10, 4))

        self.status_var = tk.StringVar()
        ttk.Label(f, textvariable=self.status_var, foreground="#555", wraplength=340).grid(
            row=19, column=0, columnspan=3, sticky="w")
        self._refresh_labels()

    def _refresh_labels(self):
        running = self.worker is not None
        self.start_btn.configure(
            text=("■  Dừng" if running else "▶  Bắt đầu") + f"  ({self.hk_label('toggle')})")
        if not running:
            self.status_var.set(f"{self.hk_label('region')} chọn vùng • {self.hk_label('hide')} ẩn/hiện")

    def _region_text(self):
        r = self.cfg["region"]
        return f"{r[2]}×{r[3]} tại ({r[0]}, {r[1]})" if r else "(chưa chọn)"

    def _interval_changed(self):
        try:
            self._set("interval", max(200, int(self.interval_var.get())))
        except (tk.TclError, ValueError):
            pass

    def _mode_changed(self):
        self._set("mode", self.mode_var.get())
        self._redraw()

    # ---- mô hình offline (QuickMT cho Anh→Việt, NLLB cho cặp khác)
    def _pair(self) -> tuple[str, str]:
        return source_code(self.cfg["ocr_lang"]), self.cfg["target"]

    def _missing_model(self):
        """Mô hình offline tốt nhất cho cặp ngôn ngữ hiện tại nhưng chưa tải (hoặc None)."""
        m = self.translator.offline.best(*self._pair())
        return m if m and not m.ready() else None

    def _refresh_model_btn(self):
        m = self._missing_model()
        if self.downloading:
            return
        if m:
            self.model_btn.configure(state="normal", text=f"Tải {m.name} ({m.size_mb} MB)")
            self.model_btn.grid()
        else:
            self.model_btn.grid_remove()

    def _pair_changed(self):
        self._refresh_model_btn()
        if self.cfg["engine"] == "offline" and self.worker:
            self._preload_model()

    def _engine_changed(self):
        engine = next(k for k, v in ENGINES.items() if v == self.engine_var.get())
        self._set("engine", engine)
        self.translator.engine = engine
        if engine == "offline":
            m = self._missing_model()
            if m is None:
                if self.worker:
                    self._preload_model()
            elif messagebox.askyesno(APP_NAME, f"Chưa có mô hình {m.name} cho cặp ngôn ngữ này. "
                                     f"Tải ngay (~{m.size_mb} MB)?", parent=self.root):
                self.download_model()

    def _preload_model(self):
        """Nạp mô hình ở luồng nền để lần dịch đầu không bị khựng."""
        m = self.translator.offline.pick(*self._pair())
        if m is None or m.loaded:
            return

        def work():
            try:
                m.load()
                self.events.put(("status", f"Đã nạp mô hình {m.name}"))
            except Exception as e:
                self.events.put(("status", f"Lỗi nạp mô hình: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def download_model(self):
        m = self._missing_model()
        if self.downloading or m is None:
            return
        self.downloading = True
        self.model_btn.configure(state="disabled", text="Đang tải...")
        self.status_var.set(f"Đang tải mô hình {m.name} (~{m.size_mb} MB), có thể mất vài phút...")

        def work():
            try:
                m.download()
                self.events.put(("model", None))
            except Exception as e:
                self.events.put(("model", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _model_downloaded(self, error):
        self.downloading = False
        self._refresh_model_btn()
        if error:
            self.status_var.set(f"Tải mô hình lỗi: {error}")
            return
        self.status_var.set("Đã tải xong mô hình offline")
        if self.cfg["engine"] == "offline" and self.worker:
            self._preload_model()

    def _memory_tick(self):
        """Gỡ mô hình offline khỏi RAM khi không dùng tới; lần dịch sau tự nạp lại."""
        limit = self.cfg.get("offline_unload_minutes", 5) * 60 if self.worker else 30
        idle = [m for m in self.translator.offline.loaded_models()
                if limit > 0 and m.idle_seconds() > limit]
        if idle:
            def work():
                for m in idle:
                    m.unload()
                trim_memory()
                names = ", ".join(m.name for m in idle)
                self.events.put(("status", f"Đã gỡ mô hình {names} khỏi RAM (không dùng tới)"))
            threading.Thread(target=work, daemon=True).start()
        self.root.after(10_000, self._memory_tick)

    def _startup_changed(self):
        try:
            set_startup(self.startup_var.get())
        except OSError as e:
            self.startup_var.set(startup_enabled())
            messagebox.showerror(APP_NAME, f"Không ghi được registry: {e}", parent=self.root)

    def set_hotkeys(self, hotkeys: dict):
        self._set("hotkeys", hotkeys)
        self.hotkeys.reload()
        self._save_config()
        self._refresh_labels()
        if self.tray:
            self.tray.update_menu()

    # ---- tray
    def _start_tray(self):
        def act(name):
            return lambda icon, item: self.events.put(("action", name))

        menu = pystray.Menu(
            pystray.MenuItem("Hiện cửa sổ", act("show"), default=True),
            pystray.MenuItem(
                lambda item: ("Dừng" if self.worker else "Bắt đầu") + f"  ({self.hk_label('toggle')})",
                act("toggle")),
            pystray.MenuItem(lambda item: f"Chọn vùng  ({self.hk_label('region')})", act("region")),
            pystray.MenuItem(lambda item: f"Ẩn/hiện bản dịch  ({self.hk_label('hide')})", act("hide")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Thoát", act("quit")),
        )
        self.tray = pystray.Icon("LiveTranslateOCR", self.icon_image, APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide_to_tray(self):
        self.root.withdraw()
        if not self.worker:
            self.root.after(500, trim_memory)
        if not self.tray_notified and self.tray:
            self.tray_notified = True
            try:
                self.tray.notify("App vẫn đang chạy dưới khay hệ thống.", APP_NAME)
            except Exception:
                pass

    def _on_close(self):
        if self.cfg["close_to_tray"]:
            self.hide_to_tray()
        else:
            self.quit()

    def _on_unmap(self, event):
        if event.widget is self.root and self.cfg["close_to_tray"] and self.root.state() == "iconic":
            self.root.after(10, self.hide_to_tray)

    # ---- actions
    def select_region(self):
        self.overlay.hide()
        self._was_visible = self.root.state() == "normal"
        self.root.withdraw()
        self.root.after(150, lambda: RegionSelector(self.root, self._region_selected))

    def _region_selected(self, region):
        if self._was_visible:
            self.root.deiconify()
        if region:
            self._set("region", region)
            self.region_var.set(self._region_text())
            self.last_result = None
            self.overlay.hide()
            self._save_config()
            if not self.worker:
                self.toggle()
        else:
            self._redraw()

    def toggle(self):
        if self.worker:
            self.worker.stop_event.set()
            self.worker = None
            self.overlay.hide()
            self.last_result = None
            self._refresh_labels()
            self.status_var.set("Đã dừng")
            self.root.after(1500, trim_memory)
        else:
            if not self.cfg["region"]:
                self.select_region()
                return
            self.worker = OcrWorker(self)
            self.worker.start()
            if self.cfg["engine"] == "offline":
                self._preload_model()
            self._refresh_labels()
            self.status_var.set("Đang chạy...")
        if self.tray:
            self.tray.update_menu()

    def toggle_hidden(self):
        self.hidden = not self.hidden
        if self.hidden:
            self.overlay.hide()
            self.panel.hide()
        else:
            self._redraw()

    def _set_text_color(self, mode: str, color: str | None = None):
        if color:
            self._set("custom_color", color)
        self._set("text_color", mode)
        self.ink_var.set(TEXT_COLORS[mode])
        custom = self.cfg["custom_color"]
        self.ink_btn.configure(bg=custom, fg=readable("#000000", custom))
        self._redraw()

    def _pick_color(self):
        color = colorchooser.askcolor(self.cfg["custom_color"], parent=self.root, title="Màu chữ dịch")[1]
        if color:  # None = bấm Huỷ
            self._set_text_color("custom", color)

    def _redraw(self):
        if self.hidden or not self.last_result or not self.worker:
            return
        blocks, trans = self.last_result
        cfg = self.cfg
        if cfg["mode"] == "overlay":
            self.panel.hide()
            self.overlay.show(cfg["region"], blocks, trans, cfg["opacity"], lambda b: _box_colors(
                b, cfg["auto_color"], cfg["text_color"], cfg["custom_color"]))
        else:
            self.overlay.hide()
            self.panel.show(cfg["region"], blocks, trans, cfg["opacity"], cfg["show_orig"])

    def _poll(self):
        actions = {
            "region": self.select_region, "toggle": self.toggle, "hide": self.toggle_hidden,
            "show": self.show_window, "quit": self.quit,
        }
        try:
            while True:
                ev = self.events.get_nowait()
                if ev[0] == "result":
                    _, blocks, trans, ms, provider = ev
                    if self.worker:
                        self.last_result = (blocks, trans)
                        self.status_var.set(f"{len(blocks)} đoạn • {ms:.0f} ms"
                                            + (f" • {provider}" if provider else ""))
                        self._redraw()
                elif ev[0] == "error":
                    if self.worker:
                        self.status_var.set("Lỗi: " + ev[1])
                elif ev[0] == "model":
                    self._model_downloaded(ev[1])
                elif ev[0] == "status":
                    self.status_var.set(ev[1])
                elif ev[0] == "action" and ev[1] in actions:
                    actions[ev[1]]()
                    if ev[1] == "quit":
                        return
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def quit(self):
        if self.worker:
            self.worker.stop_event.set()
        if self.panel.placed and self.panel.win.state() != "withdrawn":
            self.cfg["panel_geometry"] = self.panel.win.geometry()
        self._interval_changed()
        self._save_config()
        self.translator.save()
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def already_running() -> bool:
    """Chỉ cho chạy 1 bản (tránh trùng phím tắt / trùng icon khay)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    globals()["_mutex"] = k32.CreateMutexW(None, False, "Local\\LiveTranslateOCR_SingleInstance")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


if __name__ == "__main__":
    if already_running():
        if "--tray" not in sys.argv:
            r = tk.Tk(); r.withdraw()
            messagebox.showinfo(APP_NAME, "App đang chạy rồi — tìm biểu tượng dưới khay hệ thống.")
        sys.exit(0)
    kernel32.SetPriorityClass(wintypes.HANDLE(-1), 0x4000)  # dưới mức thường: khi CPU bận thì game được chạy trước
    App(start_in_tray="--tray" in sys.argv).run()
