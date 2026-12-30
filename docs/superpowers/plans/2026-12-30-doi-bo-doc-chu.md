# Đổi bộ đọc chữ — Kế hoạch thực hiện

**Goal:** Dùng PP-OCRv6 trên GPU làm bộ đọc chính, Windows OCR dự phòng, và dịch từng dòng thay vì gộp bừa.

**Architecture:** `ocr_paddle.PaddleOcr` có cùng giao diện với `WindowsOcr`; `ocr_select.create_ocr()` chọn bộ đọc.
Gộp dòng nằm ở `Block.segments` / `group_lines` trong `ocr_engine.py`, dùng chung cho cả hai.

**Tech Stack:** Python 3.14, rapidocr, onnxruntime-directml, unittest.

**Spec:** `docs/superpowers/specs/2026-12-30-doi-bo-doc-chu-design.md`

## Global Constraints
- Đọc đúng ≥ 95% số dòng trên `tests/images`; không có dòng rác.
- Chậm hơn 800 ms/lần ở chế độ Tự động thì dùng Windows OCR.
- GPU trung bình ≤ 25%, nếu vượt thì giãn nhịp quét.
- Không gửi gì lên mạng khi đọc chữ.

## Review Focus
1. Máy không có DirectML / thiếu gói: app vẫn mở và dùng Windows OCR.
2. Ảnh cắt rất nhỏ (bám chữ di chuyển): không lỗi, không trả dòng rác.
3. Dòng cũ biến mất hoặc đổi chữ tại chỗ: bộ nhớ dòng không trả chữ cũ.
4. Số thật (100, 1.91%, HP 99) không bị sửa thành chữ và ngược lại.
5. Màn hình không có chữ: trả danh sách rỗng, nhanh.

## Tasks
### 1. Bộ đáp án (`tests/images/*.json`, `tests/corpus.py`)
- `corpus.cases() -> list[(name, image, expected_lines)]`; gồm 3 ảnh thật và các hộp thoại dựng lại
  (visual novel chấm bi, Deadlock, Rebuke, Apex).
### 2. Gộp dòng (`ocr_engine.py`, `tests/test_segments.py`)
- `Block.segments`: mặc định mỗi dòng một phần; nối theo dấu hiệu trong spec mục 3.
### 3. Bộ đọc GPU (`ocr_paddle.py`, `tests/test_paddle.py`)
- `PaddleOcr(lang_tag, use_gpu=True)`: `async recognize(img, ignore=None) -> list[Block]`, `.skipped`, `.lang_tag`, `.close()`.
- Bộ nhớ dòng: khoá là ảnh dòng thu nhỏ; chỉ đọc lại khi ảnh dòng đổi.
### 4. Chọn bộ đọc (`ocr_select.py`, `app.py`, `run.bat`, `requirements.txt`)
- `create_ocr(lang_tag, choice) -> (ocr, message)`; `choice` ∈ `auto | gpu | windows`.
### 5. Kiểm tra lại các tình huống cũ và đo tải
- Chữ chạy dần, mờ dần, popup, bám chữ, FPS nhảy số; RAM, VRAM, %GPU, %CPU.
