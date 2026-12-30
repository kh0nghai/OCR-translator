"""Chọn bộ đọc chữ: PP-OCRv6 trên GPU, không được thì dùng Windows OCR."""
from __future__ import annotations

from ocr_engine import WindowsOcr

READERS = {"auto": "Tự động (ưu tiên GPU)", "gpu": "GPU (đọc đúng nhất)", "windows": "Windows (nhẹ máy)"}
TOO_SLOW_MS = 800


def _gpu_reader():
    from ocr_paddle import PaddleOcr

    return PaddleOcr


def create_ocr(lang_tag: str, choice: str):
    """Trả về (bộ đọc, ghi chú cho người dùng hoặc "")."""
    if choice == "windows":
        return WindowsOcr(lang_tag), ""
    try:
        ocr = _gpu_reader()(lang_tag)
    except Exception as e:  # thiếu gói, không có DirectML, hết bộ nhớ GPU...
        return WindowsOcr(lang_tag), f"Không dùng được GPU nên đọc chữ bằng Windows ({e})"
    if choice == "auto" and ocr.startup_ms > TOO_SLOW_MS:
        if hasattr(ocr, "close"):
            ocr.close()
        return WindowsOcr(lang_tag), "GPU quá chậm nên đọc chữ bằng Windows"
    return ocr, ""
