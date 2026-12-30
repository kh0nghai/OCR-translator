# Giao diện mới cho cửa sổ chính

Trạng thái: đã duyệt ("Duyệt, làm đi"). Ảnh mẫu: `anh/giao-dien-moi.png`.

## Vì sao
Cửa sổ cũ là một cột 18 hàng cài đặt ngang hàng nhau; việc chính (chọn vùng, bắt đầu) chìm trong đó.

## Mục tiêu
- Việc chính luôn ở cột trái: hình thu nhỏ của vùng dịch, trạng thái, nút Bắt đầu/Dừng.
- Cài đặt chia 4 trang: Dịch, Hiển thị, Hiệu năng, Ứng dụng. Không mất tuỳ chọn nào.
- Trang Hiển thị có cảnh xem thử, dùng đúng hàm chọn màu của lớp phủ thật.
- Đổi phím tắt ngay trong trang Ứng dụng. Có màu tối (mặc định) và sáng.
- Khi đang dịch thì hiện CPU/GPU app đang dùng.
- Dùng được hoàn toàn bằng bàn phím: Tab, Space/Enter, mũi tên, Esc.

## Không làm
Đổi cách dịch, đổi lớp phủ trên game, font riêng theo game.

## Các hướng đã xét
- **A. Tự vẽ trên một Canvas bằng tkinter + Pillow (đã chọn).** Đúng y ảnh mẫu, không thêm thư viện.
- **B. customtkinter / sv-ttk.** Thêm thư viện, tốn RAM, không khớp ảnh mẫu.
- **C. Cửa sổ web.** Tốn thêm cả trăm MB RAM, trái với yêu cầu chạy nhẹ khi chơi game.

## Các bước
1. `budget.py`: `Budget.share` -> (phần CPU cả máy, phần GPU) đo trên vài giây gần nhất.
2. `window.py`: `MainWindow(root, app, colors)` chỉ vẽ và nhận chuột/phím; mọi thay đổi gọi `app.change(key, value)`.
3. `app.py`: bỏ phần ttk và hộp thoại phím tắt; thêm `change`, `say`, `set_hotkeys`.
4. Kiểm tra bằng chuột/phím thật trên cửa sổ: mọi cài đặt đổi được, chữ không đè nhau hay tràn ở mọi trang.
5. Đo lại CPU/RAM: ẩn dưới khay thì không vẽ gì.
