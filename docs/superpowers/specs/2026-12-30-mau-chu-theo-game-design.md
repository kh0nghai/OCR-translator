# Màu chữ dịch giống màu chữ trong game

Trạng thái: đã duyệt ("Chỉ làm màu trước"). Font riêng từng game để đợt sau.

## Vì sao
App mới lấy màu nền của game; chữ dịch luôn đen hoặc trắng nên mất thông tin mà game gửi bằng màu
(độ hiếm của vật phẩm, dòng cảnh báo, mục menu đang chọn).

## Mục tiêu
- Chữ dịch mặc định mang màu chữ gốc, đúng cả khi chữ có viền.
- Luôn đọc được: màu quá chìm so với nền thì được làm sáng/tối thêm mà vẫn giữ sắc màu.
- Màu không nhấp nháy khi chữ đứng im, nhưng đổi theo khi mục menu được chọn.
- Không làm app nặng thêm rõ rệt.

## Không làm trong đợt này
Font theo game, viền chữ, nhớ cài đặt theo từng game, nhiều màu trong một câu.

## Các hướng đã xét
- **A. Lấy màu phần lõi nét chữ (đã chọn).** Viền chữ nằm ngoài, ruột chữ nằm trong, nên nhóm màu nằm
  sâu nhất trong nét là màu chữ.
- **B. Lấy nhóm màu khác nền nhất.** Đã thử: đúng 51/61 dòng, sai ở chữ xám viền đen vì lấy nhầm viền.
- **C. Người dùng tự chọn màu cho từng game.** Không tự động, và một game có nhiều màu chữ.

## Thiết kế
- `ocr_engine.text_color(bgr, bbox, bg) -> str | None`: màu chữ thật, `None` khi không chắc (dùng đen/trắng).
- `ocr_engine.readable(color, bg) -> str`: pha dần về trắng/đen tới khi độ tương phản ≥ 4.5.
- `Block.ink`: màu chữ thật; `Block.fg` vẫn là đen/trắng. Khung đứng im chỉ đổi `ink` khi khác hẳn
  (≥ 80/255 ở một kênh), vì chữ Terraria tự sáng tối nhẹ liên tục.
- Cài đặt "Màu chữ": Theo game (mặc định) / Đen – trắng / Tự chọn, kèm nút chọn màu. Lưu ở `text_color`
  và `custom_color`; giá trị hỏng trong file cấu hình thì quay về mặc định.

## Kiểm tra
- Chữ dựng sẵn biết trước màu: có/không viền, nhỏ/to, nền sáng/tối.
- Ảnh Terraria thật: tên vật phẩm tím, dòng Research hồng, General vàng, mục menu xám, tiêu đề trắng.
- Đứng im không đổi màu; đổi xám → vàng thì đổi; cài đặt được lưu và nạp lại.
- Đo thời gian mỗi dòng.
