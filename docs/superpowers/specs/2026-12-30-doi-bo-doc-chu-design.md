# Đổi bộ đọc chữ sang PP-OCRv6

Trạng thái: chờ duyệt

## Vì sao
Mỗi game mới lại phải sửa app. Gốc là bộ đọc chữ của Windows đọc ra rác với font game; các luật thêm
vào trước giờ chỉ dọn rác phía sau nó. Ngoài ra app mặc định gộp các dòng gần nhau thành một câu.

## Mục tiêu
- Game mới dùng được ngay, không cần thêm luật riêng cho từng game.
- Đọc đúng ít nhất 95% số dòng trên toàn bộ ảnh trong `tests/images`, không có khung chữ rác.
- Có bản dịch trong khoảng 1 giây kể từ lúc chữ hiện, trên máy GTX 1050 Ti / i5-9300H.

## Không làm trong đợt này
- Từ điển thuật ngữ game ("Inventory" → "Túi đồ"): việc riêng, làm sau.
- Đổi mô hình dịch, đổi giao diện, thêm ngôn ngữ nguồn mới.

## Coi là thất bại nếu
- Game giật rõ rệt khi app chạy.
- App không mở được trên máy không có GPU phù hợp.
- Sửa được menu này nhưng làm hỏng tooltip, hội thoại chạy chữ hoặc khung bám theo chữ.

## Các hướng đã xét
- **A. PP-OCRv6 làm bộ đọc chính, Windows OCR dự phòng (đã chọn).** Đúng 24/24 dòng ảnh menu,
  208–318 ms/lần trên GPU. Đổi lại: cài thêm vài trăm MB, dùng một phần GPU.
- **B. Chạy cả hai.** Nhanh hơn ở lần hiện đầu nhưng bản dịch nhảy từ sai sang đúng, code phức tạp hơn.
- **C. Giữ Windows OCR và vá tiếp.** Loại: chính là vòng lặp cần thoát.

## Thiết kế

### 1. Bộ đọc mới (`ocr_paddle.py`)
- Cùng cách gọi với `WindowsOcr` (`recognize`, `skipped`, `lang_tag`), nên `app.py` gần như không đổi.
- Chạy bằng `rapidocr` + `onnxruntime-directml`. Mô hình nằm sẵn trong gói, không cần mạng.
- Mỗi lần quét: tìm vị trí các dòng (~100 ms), rồi **chỉ đọc chữ ở dòng mới hoặc vừa đổi**; dòng không
  đổi dùng lại kết quả cũ.
- Ảnh đưa vào GPU theo vài kích thước cố định, vì gặp kích thước lạ lần đầu mất thêm ~300 ms.
- Bỏ dòng có độ tin cậy thấp, và bỏ chữ Hán khi ngôn ngữ nguồn là tiếng Anh.

### 2. Chọn bộ đọc
- Cài đặt "Bộ đọc chữ": Tự động (mặc định) / GPU / Windows.
- Tự động: thử GPU lúc bắt đầu; không chạy được hoặc chậm hơn 800 ms/lần thì dùng Windows và báo ở
  dòng trạng thái.
- Dừng dịch thì gỡ mô hình khỏi RAM và GPU, giống mô hình dịch hiện nay.

### 3. Gộp dòng (dùng chung cho cả hai bộ đọc)
Đảo mặc định: **mỗi dòng dịch riêng**, chỉ nối khi có dấu hiệu câu bị ngắt:
- dòng sau bắt đầu bằng chữ thường, hoặc
- dòng trước kết thúc bằng dấu phẩy hay từ nối (the, of, to, and…), hoặc
- dòng trước là câu dài (từ 4 từ) đã gần kín bề ngang và chưa có dấu kết câu.

Khoảng cách dòng rộng hơn hẳn cỡ chữ thì luôn tách (menu).
Nhãn 2 từ bị ngắt như "Spirit / Shielding" chỉ nối khi hai dòng sát nhau và cùng căn giữa.

### 4. Chữ sai còn lại
- Giữ `text_fix.py`, thêm hai việc: `loo` → `100` khi đứng ở chỗ của con số, và tách chữ dính
  ("oversleptagain" → "overslept again") bằng từ điển.
- Luật chống rác cũ (chấm bi, ô túi đồ, đọc lại chữ trắng) chỉ còn áp dụng cho Windows OCR dự phòng.

### 5. Cài đặt
- `run.bat` tự cài thư viện khi `requirements.txt` thay đổi, để bạn không phải gõ lệnh.

## Kiểm tra
- Mỗi ảnh trong `tests/images` có danh sách dòng đúng đi kèm; mọi thay đổi phải qua tất cả ảnh.
- Các tình huống đã từng lỗi: chữ chạy dần, chữ mờ dần, popup, khung bám chữ di chuyển, FPS nhảy số.
- Đo RAM, bộ nhớ GPU, % GPU và CPU khi chữ đứng yên và khi chữ đổi liên tục. Nếu GPU trung bình vượt
  25% thì giãn nhịp quét trước khi giao.
- Không đo được từ đây: FPS trong game thật. Cần bạn thử.

## An toàn
Dự án chưa có git. Trước khi sửa: `git init` và lưu bản hiện tại (bỏ qua `.venv`, `models`, cache,
`config.json`), để không ưng là quay lại được ngay. Chỉ lưu trên máy, không đẩy lên mạng.
