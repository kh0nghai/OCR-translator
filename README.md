# Live Translate OCR

Chọn một vùng màn hình (game, video, PDF, manga...), app tự đọc chữ liên tục và hiện bản dịch trực tiếp.

- **Bộ đọc chữ**: PP-OCRv6 chạy trên GPU (DirectML, offline), đọc tốt font game. Mục "Bộ đọc chữ" có 3 lựa chọn: Tự động, GPU, Windows. Máy không có GPU phù hợp hoặc GPU quá chậm thì app tự dùng OCR có sẵn của Windows. Tốn thêm khoảng 200 MB bộ nhớ GPU khi đang dịch.
- **Mỗi dòng dịch riêng** (menu, tooltip); chỉ nối các dòng khi có dấu hiệu rõ là câu bị ngắt giữa chừng.
- **Dịch**: Google Translate miễn phí (cần mạng, không cần API key). Nếu Google báo **lỗi 429** (gọi quá nhiều), app tạm nghỉ Google (1, 2, 4… phút) và tự chuyển sang **MyMemory** (~5.000 ký tự/ngày; điền email vào `"mymemory_email"` trong `config.json` để được ~50.000 ký tự/ngày).
- **Dịch offline**: chọn "Dịch bằng: Offline (trên máy)". App tự chọn mô hình theo cặp ngôn ngữ (chạy CPU qua CTranslate2):
  - **QuickMT en→vi** (~200 MB, RAM ~250 MB, ~130 ms/câu trên 1 luồng CPU) cho Anh→Việt. Giấy phép CC-BY-4.0.
  - **Meta NLLB-200 600M** (~650 MB, RAM ~700 MB, ~0.4–0.7 s/câu) cho các cặp khác (Nhật/Trung/Hàn… → Việt). Giấy phép CC-BY-NC-4.0 (phi thương mại).
  
  Nút "Tải mô hình …" (trang Dịch) hiện ra khi cặp ngôn ngữ đang chọn chưa có mô hình. Ở chế độ Online, khi Google báo 429 app tự chuyển sang mô hình offline (nếu đã tải).
- **Tiết kiệm RAM**: đọc chữ bằng GPU ~110 MB, dịch offline Anh→Việt thêm ~250 MB. Mô hình offline chỉ được nạp khi cần và tự gỡ khỏi RAM sau 30 giây kể từ lúc dừng dịch, hoặc sau 5 phút không có chữ mới khi đang chạy (đổi bằng `"offline_unload_minutes"` trong `config.json`, `0` = không bao giờ gỡ).
- Bản dịch được cache vào `translation_cache.json`: câu đã gặp không phải gọi mạng lại, kể cả lần chạy sau.
- **Nhường máy cho game**: màn hình đứng yên thì không đọc lại; cảnh động thì chỉ đọc lại dòng thật sự đổi; lúc chờ GPU thì CPU ngủ; không có gì để dịch thì lớp phủ ẩn hẳn. App chạy ở mức ưu tiên dưới game và có trần: trang Hiệu năng, "Mức dùng máy" = Nhẹ (mặc định, trung bình tối đa ~4% CPU cả máy và ~10% GPU), Cân bằng (gấp đôi, bản dịch hiện nhanh hơn trong cảnh động) hoặc Nhanh (không giới hạn). Xem `budget.py`.
- Chỉ OCR lại khi ảnh trong vùng thay đổi. Mỗi đoạn chữ được xét riêng: đoạn nào giữ nguyên ≥ 0.35 s thì dịch ngay (popup vật phẩm hiện bản dịch sau ~1 s), đoạn đang thay đổi (chữ đang chạy, ô FPS/ping nhảy số) chờ riêng, không bắt cả màn hình chờ theo.
- Câu chỉ khác nhau ở con số ("absorb 75 damage" / "absorb 100 damage") dùng lại bản dịch và thay số mới, không tốn thêm lượt dịch. Đoạn chỉ có số/ký hiệu, hoặc bản dịch giống hệt chữ gốc, thì không che lên.
- **Bỏ qua thông số** (bật sẵn, trang Dịch, "Bỏ qua số và thông số"): các dòng như `FPS 60`, `ping 46ms`, `loss 0/0`, `choke 0/0`, dòng toàn số/mã không bị dịch, không bị che, và số nhảy ở đó cũng không làm app quét lại. Chữ "PING" đứng riêng (phím trong game) vẫn được dịch. Ô "Bỏ qua dòng có từ" để tự thêm từ khoá, cách nhau dấu phẩy (vd `Kills, Accuracy`).
- **Font viết tay/pixel** (Terraria…): sửa lỗi OCR vặt bằng từ điển tiếng Anh offline (`dupli cation` → `duplication`, `V-esearch` → `Research`), không đụng vào tên riêng. Xem `text_fix.py`.
- **Dịch dần khi chữ đang chạy** (bật sẵn, cần mô hình offline): game hiện chữ từng ký tự (visual novel…) thì bản dịch tạm hiện ngay trong lúc chữ chạy và cập nhật theo, khi chữ chạy xong mới dịch bản chính thức thay thế.
- **Chữ trắng có viền trên nền sáng/hoa văn** (hộp thoại visual novel): nếu lần đọc đầu bị hoa văn nền làm rối (chấm bi bị đọc thành `oooo`), app đọc thêm một lượt trên ảnh chỉ giữ chữ trắng. Lượt này tự tắt khi không giúp ích, nên không tốn CPU ở game khác.
- Cửa sổ của app được loại khỏi ảnh chụp, nên bản dịch đè lên không bị đọc ngược lại.
- Bỏ qua lỗi OCR vặt (vd `traveler` ↔ `traveIer`, `Game` ↔ `Garne`): không dịch lại, không vẽ lại. Số phải khớp hệt (`HP 100` → `HP 99` vẫn cập nhật).
- Chữ gốc di chuyển (cuộn, nhân vật đi, camera lia…) thì khung dịch trượt mượt theo (60 khung/giây, có đoán trước theo vận tốc); lúc đó app tạm quét nhanh ~12 lần/giây, chữ dừng thì về nhịp thường.
- Bản dịch tự thu nhỏ font cho vừa khung chữ gốc và dùng màu nền lấy từ chỗ đang che.
- **Màu chữ dịch** giống màu chữ trong game (tên vật phẩm, dòng cảnh báo, mục menu đang chọn…), kể cả chữ có viền; màu quá chìm so với nền thì được làm sáng/tối thêm cho dễ đọc. Đổi ở trang Hiển thị, "Màu chữ": Giống game / Đen trắng / Tự chọn. Mỗi khung dịch chỉ có một màu.
- **Cửa sổ chính** (`window.py`, tự vẽ bằng tkinter + Pillow, không cần thư viện giao diện): cột trái luôn có vùng dịch, trạng thái, CPU/GPU app đang dùng và nút Bắt đầu/Dừng; bên phải là 4 trang Dịch, Hiển thị (có cảnh xem thử), Hiệu năng, Ứng dụng. Có màu tối và sáng, dùng được bằng bàn phím (Tab, Space, mũi tên, Esc).
- Icon khay hệ thống (đóng/thu nhỏ → xuống khay), đổi phím tắt trong app, tuỳ chọn chạy cùng Windows. Chỉ chạy 1 bản cùng lúc.

## Chạy

Nhấp đúp `run.bat` (lần đầu tự tạo `.venv` và cài thư viện), hoặc:

```powershell
.venv\Scripts\python.exe app.py
```

## Phím tắt (toàn cục, đổi được ở trang Ứng dụng)

| Phím | Chức năng |
|---|---|
| Ctrl+Alt+R | Chọn vùng |
| Ctrl+Alt+T | Bắt đầu / dừng |
| Ctrl+Alt+H | Ẩn / hiện bản dịch |

## Chế độ hiển thị

- **Đè lên chữ gốc**: mỗi đoạn được dịch và vẽ ngay tại vị trí chữ gốc; chuột click xuyên qua được.
- **Khung riêng**: bản dịch hiện trong một cửa sổ kéo/đổi cỡ được, có thể hiện kèm chữ gốc.

Cài đặt (vùng, ngôn ngữ, chế độ...) được lưu trong `config.json`.

## Test

```powershell
.venv\Scripts\python.exe -m unittest discover -v
```
