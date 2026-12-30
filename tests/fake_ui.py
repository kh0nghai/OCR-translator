"""Dựng lại giao diện game để test OCR (không cần mở game)."""
import random

from PIL import Image, ImageDraw


def inventory(cell=52, gap=5, cols=10, rows=5, sky="#2f4fd8", slot="#2b3a9e", edge="#1a2360",
              radius=10, items=False, size=(1919, 1076), at=(20, 30), seed=0):
    """Màn hình có lưới ô túi đồ kiểu Terraria, KHÔNG có chữ nào."""
    rnd = random.Random(seed)
    im = Image.new("RGB", size, sky)
    d = ImageDraw.Draw(im)
    for r in range(rows):
        for c in range(cols):
            x, y = at[0] + c * (cell + gap), at[1] + r * (cell + gap)
            d.rounded_rectangle((x, y, x + cell, y + cell), radius=radius, fill=slot, outline=edge, width=2)
            if items and rnd.random() < 0.3:
                d.line((x + 12, y + cell - 12, x + cell - 12, y + 12), fill="#8a5a36", width=6)
    return im
