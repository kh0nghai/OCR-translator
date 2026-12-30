"""Bộ ảnh kiểm tra chung: mỗi ảnh kèm danh sách dòng/câu đúng. Mọi thay đổi phải qua hết bộ này."""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

IMAGES = Path(__file__).with_name("images")
SCREEN = (1919, 1076)


def bgr(img):
    """Ảnh PIL -> mảng BGR như app đưa cho bộ đọc chữ."""
    return np.ascontiguousarray(np.asarray(img.convert("RGB"))[:, :, ::-1])


def _on_screen(img, at=(400, 150), color="#101820"):
    full = Image.new("RGB", SCREEN, color)
    full.paste(img, at)
    return full


def text_box(text, font="segoeui.ttf", size=20, width=390, bg="#3b2a1a", fg="white", dots=False, outline=None):
    """Hộp chữ tự xuống dòng như game."""
    f = ImageFont.truetype(font, size)
    rows = []
    for para in text.split("\n"):
        cur = ""
        for w in para.split():
            if cur and f.getlength(f"{cur} {w}") > width:
                rows.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        rows.append(cur)
    im = Image.new("RGB", (width + 80, 60 + int(len(rows) * size * 1.35)), bg)
    d = ImageDraw.Draw(im)
    if dots:
        for y in range(10, im.height, 34):
            for x in range(10 + (y // 34 % 2) * 17, im.width, 34):
                d.ellipse((x, y, x + 18, y + 18), fill="#ffbde1")
    for i, r in enumerate(rows):
        d.text((40, 30 + i * size * 1.35), r, font=f, fill=fg,
               **(dict(stroke_width=3, stroke_fill=outline) if outline else {}))
    return im


_VN = dict(font="calibrib.ttf", size=26, width=1050, bg="#ffe6f4", dots=True, outline="#bb5599")
_BUILT = {
    "vn_short": ('"I overslept again!"', _VN),
    "vn_long": ("I wonder if anyone will even notice that I'm late. Maybe I should just run the whole way there "
                "before the first bell rings.", _VN),
    "deadlock": ("Your bullets build up a Bleed on enemies, causing them to lose a percentage of their Max Health "
                 "over time. Also reduces Incoming Healing on the bleeding target.", {}),
    "rebuke_list": ("+20% Melee Resist\n-2s Parry Cooldown\n+Rebuttal Passive", {}),
    "rebuke_text": ("When you parry, you also gain a very brief Barrier. If the Barrier is broken before it expires, "
                    "your gun is immediately reloaded.", {}),
    "apex": ("Stores the charge for your shields. Currently has enough charge to absorb 75 damage.",
             dict(font="arialbd.ttf", bg="#1636a0")),
}


def cases():
    """[(tên, ảnh toàn màn hình, [câu đúng])]"""
    out = []
    for p in sorted(IMAGES.glob("*.json")):
        img = Image.open(p.with_suffix(".png")).convert("RGB")
        out.append((p.stem, img if img.width > 1500 else _on_screen(img), json.loads(p.read_text(encoding="utf-8"))))
    for name, (text, kw) in _BUILT.items():
        out.append((name, _on_screen(text_box(text, **kw)), text.split("\n")))
    return out
