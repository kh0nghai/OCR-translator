"""Cửa sổ chính của app, tự vẽ trên một Canvas (tkinter + Pillow, không cần thư viện giao diện nào khác).

Cửa sổ chỉ vẽ `app.cfg` và báo lại thao tác qua `app.change(khoá, giá trị)`; mọi việc còn lại là của app.
Toạ độ trong file này tính ở tỉ lệ màn hình 100%, `u()` đổi ra pixel thật.
"""
from __future__ import annotations

import ctypes
import tkinter as tk
import tkinter.font as tkfont
from ctypes import wintypes
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageTk

from ocr_select import READERS

THEMES = {
    "dark": dict(side="#1b1c1f", bg="#232529", field="#30333a", hover="#3a3e46", line="#4a4f59", text="#f1f2f4",
                 dim="#a9aeb8", screen="#2b2e34", region="#6ea8ff"),
    "light": dict(side="#e9ebee", bg="#f7f8f9", field="#dadfe6", hover="#cdd3dc", line="#b4bac4", text="#1b1d21",
                  dim="#565c67", screen="#d3d8df", region="#1f6feb"),
}
ACCENT, ACCENT_HOVER, ON_ACCENT = "#1f6feb", "#3a82f3", "#ffffff"
W, H, SIDE = 820, 520, 316
X0, X1, TOP = SIDE + 32, W - 28, 88  # mép trái, mép phải, đầu trang cài đặt
MARGIN, LEFT_W = 24, SIDE - 48

TABS = ("Dịch", "Hiển thị", "Hiệu năng", "Ứng dụng")
TARGETS = {
    "vi": "Tiếng Việt", "en": "English", "ja": "日本語", "ko": "한국어", "zh-CN": "中文(简体)", "zh-TW": "中文(繁體)",
    "fr": "Français", "de": "Deutsch", "es": "Español", "ru": "Русский", "th": "ไทย",
}
SOURCES = {"en": "Tiếng Anh", "ja": "Tiếng Nhật", "ko": "Tiếng Hàn", "zh": "Tiếng Trung", "fr": "Tiếng Pháp",
           "de": "Tiếng Đức", "es": "Tiếng Tây Ban Nha", "ru": "Tiếng Nga", "vi": "Tiếng Việt"}
ENGINES = {"online": "Google", "offline": "Máy của bạn"}
MODES = {"overlay": "Đè lên chữ gốc", "panel": "Khung riêng"}
TEXT_COLORS = {"game": "Giống game", "bw": "Đen trắng", "custom": "Tự chọn"}
LOADS = {"light": "Nhẹ", "balanced": "Cân bằng", "fast": "Nhanh"}
LOAD_HINTS = {
    "light": "Ưu tiên FPS của game. Trung bình tối đa 4% CPU và 10% GPU. Cảnh động thì bản dịch hiện chậm hơn.",
    "balanced": "Tối đa 8% CPU và 20% GPU. Bản dịch hiện nhanh hơn trong cảnh động.",
    "fast": "Không giới hạn. Chỉ nên dùng khi FPS còn dư nhiều.",
}
HOTKEYS = {"region": "Chọn vùng", "toggle": "Bắt đầu hoặc dừng", "hide": "Ẩn hoặc hiện bản dịch"}
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
DEFAULT_HOTKEYS = {
    "region": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("R"), "label": "Ctrl+Alt+R"},
    "toggle": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("T"), "label": "Ctrl+Alt+T"},
    "hide": {"mods": MOD_CONTROL | MOD_ALT, "vk": ord("H"), "label": "Ctrl+Alt+H"},
}
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def read_hotkey(vk: int, keysym: str, ctrl=False, alt=False, shift=False, win=False) -> dict | None:
    """Tổ hợp phím vừa nhấn; None nếu chưa đủ (cần ít nhất một phím Ctrl/Alt/Shift/Win và một phím thường)."""
    held = [(MOD_CONTROL, "Ctrl", ctrl), (MOD_ALT, "Alt", alt), (MOD_SHIFT, "Shift", shift), (MOD_WIN, "Win", win)]
    held = [(mod, name) for mod, name, down in held if down]
    if vk in _MODIFIER_VKS or not held:
        return None
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        key = chr(vk)
    elif 0x70 <= vk <= 0x87:
        key = f"F{vk - 0x6F}"
    else:
        key = keysym.capitalize()
    return {"mods": sum(mod for mod, _ in held), "vk": vk, "label": "+".join([name for _, name in held] + [key])}


def preview_image(w: int, h: int, k: float, cfg: dict, colors: Callable) -> Image.Image:
    """Cảnh game mẫu: bên trái là chữ gốc, bên phải là bản dịch theo đúng cài đặt hiện tại."""
    def font(file, size):
        try:
            return ImageFont.truetype(file, round(size * k))
        except OSError:  # Windows thiếu font viết tay
            return ImageFont.truetype("segoeui.ttf", round(size * k))

    def at(*values):
        return [v * k for v in values]

    im = Image.new("RGB", (round(w * k), round(h * k)))
    d = ImageDraw.Draw(im)
    for y in range(im.height):
        part = min(1, y / im.height * 1.25)
        d.line((0, y, im.width, y), fill=tuple(round(a + (b - a) * part) for a, b in zip((58, 74, 104), (196, 150, 122))))
    for color, points in (("#5b5d78", (0, .78, .16, .52, .3, .7, .5, .44, .68, .72, .86, .5, 1, .66)),
                          ("#33413f", (0, .9, .25, .8, .55, .9, .8, .79, 1, .88))):
        ridge = [(x * im.width, y * im.height) for x, y in zip(points[::2], points[1::2])]
        d.polygon([*ridge, (im.width, im.height), (0, im.height)], fill=color)

    lines = (("Finch Staff", "Gậy chim sẻ", "#a9a7f0"), ("11 summon damage", "11 sát thương triệu hồi", "#f2f2f4"),
             ("Research 1 more", "Nghiên cứu thêm 1", "#f08cc0"))
    box, back = (w - 3 * 14) / 2, "#1d1d5c"

    def tooltip(x):
        d.rounded_rectangle(at(x, 14, x + box, h - 14), 8 * k, back, "#0f0f34", round(1.5 * k))
        for i, (text, _, color) in enumerate(lines):
            d.text(at(x + 14, 21 + i * 30), text, font=font("segoeprb.ttf", 14), fill=color,
                   stroke_width=round(k), stroke_fill="#0c0c28")

    tooltip(14)
    x = 28 + box
    if cfg["mode"] == "overlay":
        tooltip(x)
    under = im.copy()
    if cfg["mode"] == "overlay":
        for i, (_, text, color) in enumerate(lines):
            line = SimpleNamespace(bg=back, fg="#ffffff", ink=color)
            bg, fg = colors(line, cfg["auto_color"], cfg["text_color"], cfg["custom_color"])
            y = 21 + i * 30
            d.rectangle(at(x + 11, y, x + box - 9, y + 28), fill=bg)
            d.text(at(x + 14, y + 2), text, font=font("segoeui.ttf", 16), fill=fg)
    else:
        bg, fg = colors(SimpleNamespace(bg=None, fg=None, ink=None), False, "bw", "")
        d.rectangle(at(x, 14, x + box, h - 14), fill=bg)
        y = 20
        for text, translated, _ in lines:
            if cfg["show_orig"]:
                d.text(at(x + 12, y), text, font=font("segoeui.ttf", 10), fill="#8a94a3")
                y += 12
            d.text(at(x + 12, y), translated, font=font("segoeui.ttf", 13 if cfg["show_orig"] else 15), fill=fg)
            y += 19 if cfg["show_orig"] else 30
    return Image.blend(under, im, cfg["opacity"])


@dataclass
class Control:
    """Một chỗ bấm được. `label` là tên để tìm và để giữ tiêu điểm bàn phím qua các lần vẽ."""
    label: str
    x: float
    y: float
    w: float
    h: float
    do: Callable
    radius: float = 8
    drag: bool = False              # thanh trượt: `do` nhận vị trí 0..1
    arrow: Callable | None = None   # phím mũi tên: nhận -1 hoặc 1

    def has(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h


class MainWindow:
    def __init__(self, root: tk.Tk, app, colors: Callable):
        self.root, self.app, self.colors = root, app, colors
        self.k = root.winfo_fpixels("1i") / 96
        families = set(tkfont.families(root))
        self.fonts = [new if new in families else old for new, old in (
            ("Segoe UI Variable Text", "Segoe UI"), ("Segoe UI Variable Text Semibold", "Segoe UI Semibold"))]
        self.canvas = tk.Canvas(root, width=self.u(W), height=self.u(H), highlightthickness=0, bd=0)
        self.canvas.pack()
        self.words = tk.Entry(root, relief="flat", bd=0, highlightthickness=0)
        self.words.insert(0, app.cfg["ignore_words"])
        self.words_item = self.canvas.create_window(0, 0, window=self.words, anchor="w", state="hidden")

        self.controls: list[Control] = []
        self.tab = TABS[0]
        self.focus: str | None = None                # tên chỗ đang có tiêu điểm bàn phím
        self.popup: tuple | None = None              # danh sách đang mở: (x, y, rộng, {giá trị: nhãn}, khoá)
        self.popup_at = 0                            # dòng đang trỏ tới trong danh sách
        self.capture: str | None = None              # phím tắt đang chờ nhấn tổ hợp mới
        self.key_note = ""
        self.mouse: tuple[float, float] | None = None
        self.hovered: str | None = None
        self.dragging: Control | None = None
        self.stale = False                           # đang ẩn mà nội dung đã đổi -> hiện lại thì vẽ
        self.theme = ""
        self.shapes: dict[tuple, ImageTk.PhotoImage] = {}
        self.preview: tuple | None = None

        c = self.canvas
        c.bind("<Button-1>", self._press)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", lambda e: setattr(self, "dragging", None))
        c.bind("<Motion>", self._move)
        c.bind("<Leave>", self._move)
        root.bind("<KeyPress>", self._key)
        root.bind("<Map>", lambda e: self.draw() if e.widget is root and self.stale else None)
        self.words.bind("<FocusOut>", lambda e: self._save_words())
        self.draw()

    # ---------------------------------------------------------------- nét vẽ cơ bản
    def u(self, v: float) -> int:
        return round(v * self.k)

    def _font(self, size: float, bold: bool) -> tuple[str, int]:
        return self.fonts[bold], -self.u(size)

    def _width(self, text: str, size: float, bold=False) -> float:
        return tkfont.Font(root=self.root, font=self._font(size, bold)).measure(text) / self.k

    def _shape(self, x, y, w, h, radius, fill, outline=None, line=1.0) -> None:
        key = (self.u(w), self.u(h), radius, fill, outline, line)
        if key not in self.shapes:  # vẽ to gấp 4 rồi thu lại cho mép mịn
            im = Image.new("RGBA", (max(1, key[0]) * 4, max(1, key[1]) * 4), (0, 0, 0, 0))
            ImageDraw.Draw(im).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius * 4 * self.k, fill, outline,
                                                 round(line * 4 * self.k) if outline else 0)
            self.shapes[key] = ImageTk.PhotoImage(im.resize((im.width // 4, im.height // 4), Image.LANCZOS), master=self.root)
        self.canvas.create_image(self.u(x), self.u(y), image=self.shapes[key], anchor="nw", tags="ui")

    def _text(self, x, y, text, size=14.0, color=None, bold=False, anchor="w", width=0.0, tags="ui") -> int:
        return self.canvas.create_text(self.u(x), self.u(y), text=text, font=self._font(size, bold), anchor=anchor,
                                       fill=color or self.t["text"], width=self.u(width), tags=tags)

    def _hint(self, x, y, text, width=0.0, anchor="nw") -> int:
        return self._text(x, y, text, 12.5, self.t["dim"], anchor=anchor, width=width)

    def _add(self, control: Control) -> None:
        self.controls.append(control)
        if control.label == self.focus and not self.popup:
            self._shape(control.x - 3, control.y - 3, control.w + 6, control.h + 6, control.radius + 3, None,
                        self.t["region"], 2)

    def _over(self, x, y, w, h) -> bool:
        return bool(self.mouse and not self.popup and x <= self.mouse[0] <= x + w and y <= self.mouse[1] <= y + h)

    def _field(self, x, y, w, h=34.0) -> None:
        self._shape(x, y, w, h, 8, self.t["hover" if self._over(x, y, w, h) else "field"])

    # ---------------------------------------------------------------- các loại điều khiển
    def _row(self, y, label, hint="") -> None:
        self._text(X0, y + (10 if hint else 17), label)
        if hint:
            self._hint(X0, y + 22, hint)

    def _button(self, x, y, w, h, text, do) -> None:
        self._field(x, y, w, h)
        self._text(x + w / 2, y + h / 2, text, 13.5, anchor="center")
        self._add(Control(text, x, y, w, h, do))

    def _segmented(self, y, w, options: dict, key: str) -> None:
        x = X1 - w
        self._shape(x, y, w, 34, 8, self.t["field"])
        need = {v: self._width(text, 13.5) for v, text in options.items()}
        spare, x = (w - 6 - sum(need.values())) / len(options), x + 3
        for value, text in options.items():
            cell, on = need[value] + spare, self.app.cfg[key] == value
            if on:
                self._shape(x, y + 3, cell, 28, 6, ACCENT)
            color = ON_ACCENT if on else self.t["text" if self._over(x, y, cell, 34) else "dim"]
            self._text(x + cell / 2, y + 17, text, 13.5, color, anchor="center")
            self._add(Control(text, x, y, cell, 34, lambda v=value: self._change(key, v), 7))
            x += cell

    def _switch(self, y, label, on: bool, key: str, hint="") -> None:
        self._row(y, label, hint)
        x, top = X1 - 42, y + (8 if hint else 5)
        self._shape(x, top, 42, 24, 12, ACCENT if on else self.t["field"], None if on else self.t["line"])
        self._shape(x + (21 if on else 3), top + 3, 18, 18, 9, "#ffffff" if on else self.t["dim"])
        self._add(Control(label, X0 - 8, y - 4, X1 - X0 + 16, 50 if hint else 42, lambda: self._change(key, not on), 10))

    def _dropdown(self, y, w, label, options: dict, key: str) -> None:
        self._row(y, label)
        x, value = X1 - w, self.app.cfg[key]
        self._field(x, y, w)
        self._text(x + 12, y + 17, options.get(value, value), 13.5)
        cx, cy, d = self.u(x + w - 18), self.u(y + 17), self.u(4)
        self.canvas.create_line(cx - d, cy - d // 2, cx, cy + d // 2, cx + d, cy - d // 2, fill=self.t["dim"],
                                width=self.u(1.5), capstyle="round", tags="ui")

        def show():
            self.popup, self.popup_at = (x, y + 38, w, options, key), list(options).index(value) if value in options else 0
            self.draw()

        def arrow(step):
            values = list(options)
            i = values.index(value) + step if value in options else 0
            if 0 <= i < len(values):
                self._change(key, values[i])
        self._add(Control(label, x, y, w, 34, show, arrow=arrow))

    def _slider(self, y, w, label, key, low, high, step, shown: str) -> None:
        self._row(y, label)
        x, value = X1 - 260, min(high, max(low, self.app.cfg[key]))
        part = (value - low) / (high - low)
        self._shape(x, y + 15, w, 4, 2, self.t["line"])
        self._shape(x, y + 15, max(4, part * w), 4, 2, ACCENT)
        self._shape(x + part * (w - 18), y + 8, 18, 18, 9, "#ffffff", ACCENT, 2)
        self._text(X1, y + 17, shown, 13.5, anchor="e")

        def put(new):
            new = round(min(high, max(low, new)) / step) * step
            new = round(new, 2) if isinstance(step, float) else int(new)
            if new != self.app.cfg[key]:
                self._change(key, new)
        self._add(Control(label, x, y + 4, w, 26, lambda at: put(low + at * (high - low)), drag=True,
                          arrow=lambda sign: put(value + sign * step)))

    # ---------------------------------------------------------------- cột trái: việc chính
    def _draw_left(self) -> None:
        t, cfg, w = self.t, self.app.cfg, LEFT_W
        self.canvas.create_rectangle(0, 0, self.u(SIDE), self.u(H), fill=t["side"], width=0, tags="ui")
        vx, vy, vw, vh = self._screen()
        scale = min(w / vw, 151 / vh)
        mw, mh = vw * scale, vh * scale
        mx, my = MARGIN + (w - mw) / 2, MARGIN + (151 - mh) / 2
        self._shape(mx, my, mw, mh, 10, t["screen"])
        region = cfg["region"]
        if region:
            x, y, rw, rh = region
            pad = 6
            x0, y0 = mx + max(pad, (x - vx) * scale), my + max(pad, (y - vy) * scale)
            x1, y1 = mx + min(mw - pad, (x - vx + rw) * scale), my + min(mh - pad, (y - vy + rh) * scale)
            self._shape(x0, y0, max(8, x1 - x0), max(8, y1 - y0), 4, t["region"] + "2e", t["region"], 2)
            part = rw * rh / (vw * vh)
            size = f"{rw} × {rh}"
            note = "Gần cả màn hình" if part > 0.8 else f"Khoảng {max(1, round(part * 100))}% màn hình"
        else:
            size, note = "Chưa chọn vùng", "Khoanh chỗ có chữ"
        self._text(MARGIN, 202, size, 15, bold=True)
        self._hint(MARGIN, 214, note)
        self._button(MARGIN + w - 104, 193, 104, 36, "Chọn vùng", self.app.select_region)

        self.status_title = self._text(MARGIN, 0, "", 15, bold=True)
        self.status_note = self._hint(MARGIN, 0, "", width=w, anchor="sw")
        self.status_usage = [self._text(x, 412, "", size, color) for x, size, color in (
            (MARGIN, 12.5, t["dim"]), (MARGIN + 30, 13.5, None), (MARGIN + 76, 12.5, t["dim"]), (MARGIN + 107, 13.5, None))]
        self.refresh_status()

        running, y = self.app.worker is not None, H - MARGIN - 52
        over = self._over(MARGIN, y, w, 52)
        self._shape(MARGIN, y, w, 52, 10, t["hover" if over else "field"] if running else ACCENT_HOVER if over else ACCENT)
        color, label = (t["text"], "Dừng dịch") if running else (ON_ACCENT, "Bắt đầu dịch")
        self._text(MARGIN + 20, y + 26, label, 16, color, bold=True)
        self._text(MARGIN + w - 20, y + 26, cfg["hotkeys"]["toggle"]["label"], 13, color, anchor="e")
        self._add(Control(label, MARGIN, y, w, 52, self.app.toggle, 10))

    @staticmethod
    def _screen() -> tuple[int, int, int, int]:
        """(x, y, rộng, cao) của toàn bộ các màn hình."""
        return tuple(ctypes.windll.user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))

    def refresh_status(self) -> None:
        """Chỉ thay chữ trạng thái, không vẽ lại cả cửa sổ (được gọi sau mỗi lần quét)."""
        if self._hidden():
            return
        c, app, running = self.canvas, self.app, self.app.worker is not None
        usage = app.usage if running else None
        for item, text in zip(self.status_usage, ("CPU", f"{usage[0]:.0%}", "GPU", f"{usage[1]:.0%}") if usage else [""] * 4):
            c.itemconfigure(item, text=text)
        c.itemconfigure(self.status_title, text="Đang dịch" if running else "Chưa chạy")
        c.itemconfigure(self.status_note, text=app.status or "Bấm nút dưới hoặc nhấn phím tắt trong game")
        c.coords(self.status_note, self.u(MARGIN), self.u(396 if usage else 424))
        c.coords(self.status_title, self.u(MARGIN), c.bbox(self.status_note)[1] - self.u(12))

    # ---------------------------------------------------------------- bốn trang cài đặt
    def _page_translate(self, y) -> None:
        app, cfg, w = self.app, self.app.cfg, 230
        sources = {tag: f"{SOURCES[tag.split('-')[0]]} ({tag})" if tag.split("-")[0] in SOURCES else tag
                   for tag in app.ocr_langs}
        self._dropdown(y, w, "Chữ trong game", sources, "ocr_lang")
        self._dropdown(y + 48, w, "Dịch sang", TARGETS, "target")
        self._row(y + 96, "Dịch bằng")
        self._segmented(y + 96, w, ENGINES, "engine")
        missing = app.missing_model()
        if app.downloading:
            self._hint(X1 - w, y + 136, "Đang tải mô hình...")
        elif missing:
            self._button(X1 - w, y + 138, w, 30, f"Tải mô hình {missing.name} ({missing.size_mb} MB)", app.download_model)
        else:
            self._hint(X1 - w, y + 136, "Cần mạng, nhẹ RAM hơn" if cfg["engine"] == "online"
                       else "Không cần mạng, tốn thêm 250 MB RAM")
        y += 180
        self._switch(y, "Dịch dần khi chữ đang chạy", cfg["progressive"], "progressive", "Hợp với hội thoại hiện từng chữ")
        self._switch(y + 58, "Bỏ qua số và thông số", cfg["ignore_stats"], "ignore_stats",
                     "FPS, ping, dung lượng, giờ, đường link")
        y += 118
        self._row(y, "Bỏ qua dòng có từ")
        self._shape(X1 - w, y, w, 34, 8, self.t["field"])
        self.words.configure(bg=self.t["field"], fg=self.t["text"], insertbackground=self.t["text"], font=self._font(13.5, False))
        self.canvas.coords(self.words_item, self.u(X1 - w + 12), self.u(y + 17))
        self.canvas.itemconfigure(self.words_item, width=self.u(w - 24), state="hidden" if self.popup else "normal")
        self._add(Control("Bỏ qua dòng có từ", X1 - w, y, w, 34, self.words.focus_set))
        self._hint(X1 - w, y + 40, "Ví dụ: Kills, Accuracy")

    def _page_display(self, y) -> None:
        cfg, w, h = self.app.cfg, X1 - X0, 130
        key = tuple(cfg[k] for k in ("mode", "auto_color", "text_color", "custom_color", "opacity", "show_orig"))
        if not self.preview or self.preview[0] != key:
            im = preview_image(w, h, self.k * 2, cfg, self.colors)
            mask = Image.new("L", im.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), 20 * self.k, 255)
            im.putalpha(mask)
            self.preview = key, ImageTk.PhotoImage(im.resize((self.u(w), self.u(h)), Image.LANCZOS), master=self.root)
        self.canvas.create_image(self.u(X0), self.u(y - 4), image=self.preview[1], anchor="nw", tags="ui")
        y += 142
        self._row(y, "Bản dịch nằm ở")
        self._segmented(y, 260, MODES, "mode")
        if cfg["mode"] == "overlay":
            y += 48
            self._row(y, "Màu chữ")
            self._segmented(y, 260, TEXT_COLORS, "text_color")
            if cfg["text_color"] == "custom":
                y += 48
                self._row(y, "Màu tự chọn")
                self._shape(X1 - 260, y + 4, 26, 26, 6, cfg["custom_color"], self.t["line"])
                self._button(X1 - 224, y, 104, 34, "Đổi màu", self.app.pick_color)
            self._switch(y + 48, "Nền giống game", cfg["auto_color"], "auto_color")
        else:
            self._switch(y + 48, "Hiện cả chữ gốc", cfg["show_orig"], "show_orig")
        self._slider(y + 96, 210, "Độ đậm", "opacity", 0.4, 1.0, 0.05, f"{cfg['opacity']:.0%}")

    def _page_load(self, y) -> None:
        cfg = self.app.cfg
        self._row(y, "Mức dùng máy")
        self._segmented(y, 260, LOADS, "load")
        self._hint(X1 - 260, y + 44, LOAD_HINTS[cfg["load"]], width=260)
        y += 118
        self._slider(y, 190, "Quét màn hình mỗi", "interval", 200, 3000, 100,
                     f"{cfg['interval'] / 1000:.1f} giây".replace(".", ","))
        self._dropdown(y + 52, 260, "Bộ đọc chữ", READERS, "reader")

    def _page_app(self, y) -> None:
        for name, label in HOTKEYS.items():
            self._row(y, label)
            self._field(X1 - 160, y, 160)
            waiting = self.capture == name
            self._text(X1 - 80, y + 17, "Nhấn phím mới" if waiting else self.app.cfg["hotkeys"][name]["label"], 13.5,
                       self.t["region"] if waiting else None, anchor="center")
            self._add(Control(f"Phím: {label}", X1 - 160, y, 160, 34, lambda n=name: self._start_capture(n)))
            y += 46
        self._hint(X0, y + 10, self.key_note or "Bấm vào ô rồi nhấn tổ hợp phím mới.", width=330)
        self._text(X1, y + 18, "Về mặc định", 13, self.t["region"], anchor="e")
        self._add(Control("Về mặc định", X1 - 84, y + 6, 88, 24, self._default_hotkeys, 5))
        y += 58
        self._switch(y, "Đóng cửa sổ thì thu xuống khay", self.app.cfg["close_to_tray"], "close_to_tray",
                     "App vẫn chạy ở góc phải thanh tác vụ")
        self._switch(y + 60, "Mở cùng Windows", self.app.startup, "startup")
        self._row(y + 108, "Giao diện")
        self._segmented(y + 108, 160, {"dark": "Tối", "light": "Sáng"}, "theme")

    # ---------------------------------------------------------------- vẽ cả cửa sổ
    def _hidden(self) -> bool:
        """Đang ẩn dưới khay thì khỏi vẽ; đánh dấu để vẽ bù khi hiện lại."""
        hidden = self.root.state() != "normal"
        self.stale = self.stale or hidden
        return hidden

    def draw(self) -> None:
        if self._hidden() and self.controls:
            return
        self.stale = False
        theme = self.app.cfg["theme"]
        self.t, c = THEMES[theme], self.canvas
        c.delete("ui")
        if len(self.shapes) > 200:
            self.shapes.clear()
        c.itemconfigure(self.words_item, state="hidden")
        c.configure(bg=self.t["bg"])
        self.controls = []
        self._draw_left_and_tabs()
        if self.popup:
            self._draw_popup()
        if theme != self.theme:
            self.theme = theme
            self._color_title_bar()

    def _draw_left_and_tabs(self) -> None:
        self.status_usage = []
        self._draw_left()
        x = X0
        for name in TABS:
            w, on = self._width(name, 15, True), self.tab == name
            self._text(x, 38, name, 15, self.t["text" if on or self._over(x - 6, 22, w + 12, 32) else "dim"], bold=True)
            if on:
                self._shape(x, 56, w, 3, 1.5, ACCENT)
            self._add(Control(name, x - 6, 22, w + 12, 32, lambda n=name: self._open_tab(n)))
            x += w + 28
        pages = (self._page_translate, self._page_display, self._page_load, self._page_app)
        pages[TABS.index(self.tab)](TOP)

    def _draw_popup(self) -> None:
        x, y, w, options, key = self.popup
        row = min(34, (H - 24) / len(options))
        y = min(y, H - 8 - row * len(options) - 8)
        self.controls = [Control("", 0, 0, W, H, self._close_popup)]
        self._shape(x, y, w, row * len(options) + 8, 8, self.t["field"], self.t["line"])
        for i, (value, text) in enumerate(options.items()):
            top, on = y + 4 + i * row, value == self.app.cfg[key]
            if on or i == self.popup_at:
                self._shape(x + 4, top, w - 8, row, 6, ACCENT if on else self.t["hover"])
            self._text(x + 14, top + row / 2, text, 13.5, ON_ACCENT if on else None)
            if on and i == self.popup_at:
                self._shape(x + 4, top, w - 8, row, 6, None, self.t["region"], 2)
            self.controls.append(Control(text, x, top, w, row, lambda v=value: self._pick(v)))

    def _color_title_bar(self) -> None:
        """Thanh tiêu đề cùng màu với cột trái (Windows 11; bản cũ hơn thì bỏ qua)."""
        self.root.update_idletasks()
        hwnd = wintypes.HWND(ctypes.windll.user32.GetParent(self.root.winfo_id()))
        side = self.t["side"]
        for attribute, value in ((20, int(self.theme == "dark")), (35, int(side[5:7] + side[3:5] + side[1:3], 16))):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(ctypes.c_int(value)), 4)

    # ---------------------------------------------------------------- thao tác
    def _change(self, key: str, value) -> None:
        self.app.change(key, value)
        self.draw()

    def _open_tab(self, name: str) -> None:
        self.tab, self.capture, self.key_note = name, None, ""
        self.draw()

    def _close_popup(self) -> None:
        self.popup = None
        self.draw()

    def _pick(self, value) -> None:
        key, self.popup = self.popup[4], None
        self._change(key, value)

    def _save_words(self) -> None:
        if self.words.get() != self.app.cfg["ignore_words"]:
            self.app.change("ignore_words", self.words.get())

    def _start_capture(self, name: str) -> None:
        self.capture, self.key_note = name, "Cần có Ctrl, Alt, Shift hoặc Win. Esc để thôi."
        self.draw()

    def take_hotkey(self, combo: dict) -> None:
        """Nhận tổ hợp mới cho phím tắt đang chờ; từ chối nếu chức năng khác đang dùng."""
        keys = self.app.cfg["hotkeys"]
        owner = next((n for n, v in keys.items() if n != self.capture and (v["mods"], v["vk"]) == (combo["mods"], combo["vk"])), None)
        if owner:
            self.key_note = f"{combo['label']} đang dùng cho \"{HOTKEYS[owner]}\"."
        else:
            name, self.capture, self.key_note = self.capture, None, ""
            self.app.set_hotkeys({**keys, name: combo})
        self.draw()

    def _default_hotkeys(self) -> None:
        self.capture, self.key_note = None, ""
        self.app.set_hotkeys({k: dict(v) for k, v in DEFAULT_HOTKEYS.items()})
        self.draw()

    # ---------------------------------------------------------------- chuột
    def _find(self, e) -> Control | None:
        return next((c for c in reversed(self.controls) if c.has(e.x / self.k, e.y / self.k)), None)

    def _press(self, e) -> None:
        self.canvas.focus_set()  # rời ô nhập chữ -> lưu lại
        self.focus = None
        control = self._find(e)
        if self.capture and not (control and control.label.startswith("Phím:")):
            self.capture, self.key_note = None, ""
        if control is None:
            self.draw()
        elif control.drag:
            self.dragging = control
            self._drag(e)
        else:
            control.do()

    def _drag(self, e) -> None:
        if self.dragging:
            c = self.dragging
            c.do(min(1.0, max(0.0, (e.x / self.k - c.x - 9) / (c.w - 18))))

    def _move(self, e) -> None:
        inside = e.type != tk.EventType.Leave
        control = self._find(e) if inside else None
        label = control.label if control else None
        if label == self.hovered or self.dragging:
            return
        self.hovered, self.mouse = label, (e.x / self.k, e.y / self.k) if inside else None
        self.canvas.configure(cursor="hand2" if control and label else "")
        if self.popup and control and label:
            self.popup_at = self.controls.index(control) - 1
        self.draw()

    # ---------------------------------------------------------------- bàn phím
    def _key(self, e) -> str | None:
        if self.capture:
            return self._key_capture(e)
        if self.popup:
            return self._key_popup(e.keysym)
        if e.keysym in ("Tab", "ISO_Left_Tab"):
            self._next(-1 if e.state & 1 or e.keysym != "Tab" else 1)
            return "break"
        if self.root.focus_get() is self.words:
            if e.keysym == "Return":
                self._save_words()
            return None
        control = next((c for c in self.controls if c.label == self.focus), None)
        if control is None:
            return None
        if e.keysym in ("space", "Return") and not control.drag:
            control.do()
        elif e.keysym in ("Left", "Up", "Right", "Down") and control.arrow:
            control.arrow(-1 if e.keysym in ("Left", "Up") else 1)
        return "break"

    def _next(self, step: int) -> None:
        labels = [c.label for c in self.controls]
        i = labels.index(self.focus) + step if self.focus in labels else 0 if step > 0 else -1
        self.focus = labels[i % len(labels)]
        self.draw()
        if self.focus == "Bỏ qua dòng có từ":
            self.words.focus_set()
        else:
            self.canvas.focus_set()

    def _key_popup(self, key: str) -> str:
        values = list(self.popup[3])
        if key in ("Up", "Down"):
            self.popup_at = min(len(values) - 1, max(0, self.popup_at + (1 if key == "Down" else -1)))
            self.draw()
        elif key in ("Return", "space"):
            self._pick(values[self.popup_at])
        elif key in ("Escape", "Tab"):
            self._close_popup()
        return "break"

    def _key_capture(self, e) -> str:
        if e.keysym == "Escape":
            self.capture, self.key_note = None, ""
            self.draw()
            return "break"
        down = [bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000) for vk in (0x11, 0x12, 0x10, 0x5B, 0x5C)]
        combo = read_hotkey(e.keycode, e.keysym, down[0], down[1], down[2], down[3] or down[4])
        if combo:
            self.take_hotkey(combo)
        return "break"
