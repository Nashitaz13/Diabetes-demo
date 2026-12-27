# Kiểm tra ứng dụng với API Docker ngày 26/12/2026

**7/8 ca đạt.** Gateway trả HTTP 200 khi gọi trực tiếp với `time_in_hospital = -1`. Ca 2 yêu cầu HTTP 422. Script kết thúc với mã 1 sau khi chạy đủ tám ca. Không sửa nền tảng, không chạy lại để thay kết quả.

Giờ bên dưới theo UTC+7. Dùng Project Diabetes và episode Live đang mở của lượt 26/12, chính sách phiên bản 5, Champion `b24f2008`. Không thay đồng hồ, ngưỡng, quota, policy, tag image hay volume. Flask xử lý biểu mẫu qua test client trong tiến trình. Gateway, Control Plane, Inbox và sổ cái là API Docker thật. Đã kiểm tra riêng hai trang bằng Chromium sau khi kết thúc script.

| Ca | Giờ | Kết quả | Quan sát |
|---|---|---|---|
| 1 | 22:06:30 | Đạt | Mẫu hợp lệ trả mã dự đoán, điểm trong [0, 1] và phiên bản b24f2008. |
| 2 | 22:06:30 | Không đạt | Gọi thẳng Gateway với số ngày nằm viện âm vẫn nhận HTTP 200. |
| 3 | 22:06:30 | Đạt | Ghi nhãn dương trước hạn, SQLite lưu 1, đồng bộ gửi 0. |
| 4 | 22:06:30 | Đạt | App trả HTTP 422 khi ghi nhãn âm sớm, kết quả còn trống. |
| 5 | 22:06:30 | Đạt | Không liên lạc được lưu cờ riêng, không tạo nhãn âm. |
| 6 | 22:11:45 | Đạt | Mục Verify đủ hạn khớp mã dự đoán, mã mục và cửa sổ. Ngân sách đã dùng và sổ cái cùng tăng từ 512 lên 513. |
| 7 | 22:11:45 | Đạt | Gửi lại cùng khóa nhận lại HTTP 201. Đồng bộ thêm trả 0. Hai bộ đếm vẫn là 513. |
| 8 | 22:13:36 | Đạt | Sau hạn 22:13:32 của yêu cầu đầu, mục thứ hai vẫn giữ nhãn UCI trong SQLite, có cờ hết hạn và chưa gửi. Ngân sách vẫn là 513. |

Giờ ca 1–5 là mốc ba dự đoán liên tiếp của nhóm ca này trong log Gateway. Giờ ca 8 là lúc kết thúc kiểm tra. Ca 8 xác minh hành vi khi yêu cầu đã hết hạn, không chủ động tạo thêm yêu cầu cho cùng dự đoán.

## Lô dữ liệu và phạm vi

Lệnh `replay.py predict --count 3000 --seed 445 --align 300 --delay 60 --workers 2` dùng nhãn UCI gốc, không bật diễn tập. Từ 22:05:03 đến 22:06:26, cả 3.000 dự đoán dùng cùng phiên bản. Tiếp đó chạy `smoke_api.py --live-demo --batch <SQLite của lô>` từ 22:06:27 đến 22:13:37. Cửa sổ 61 có 3.003 bản ghi vì gồm cả hai mẫu hợp lệ và một mẫu sai gửi thẳng tới Gateway. Chỉ một nhãn Verify được mở. Quyết định là HOLD. Không có lượt huấn luyện mới trong phép kiểm này.

Lúc 22:16, Chromium mở ứng dụng trên loopback, điền mẫu, gửi biểu mẫu và nhận HTTP 303. [Trang nhân viên](../ui-v2-live/staff.png) hiển thị 11,19% với ngưỡng 10,99%. Ngày trên màn hình theo đồng hồ mô phỏng. [Trang giám sát trực tiếp](../ui-v2-live/monitor.png) hiển thị riêng lượt bảo trì gần nhất của Project và cửa sổ 61. Gate từ chối thuộc lượt bảo trì trước. Tổng số nhãn trên trang gồm các cửa sổ trước đó.

## Khôi phục

Đã lưu danh sách 17 container ban đầu. Lúc 21:58:45 dừng 11 dịch vụ `encantado-*`, giữ nguyên năm runtime và một container RQ2. Khởi động lại các dịch vụ cần thiết của `mlops-demo`, dùng runtime demo đang chạy. Sau khi chụp ảnh, dừng các dịch vụ demo vừa bật và khởi động lại đúng 11 dịch vụ cũ. Lúc 22:17:30 đã khớp 17/17 container và cả năm healthcheck đều khỏe. RAM trống thấp nhất trong 269 lần lấy mẫu là 4.970 MiB.

## Tệp đối chiếu

- [Kết quả script](checks.txt) và [phiên bản image](images.txt).
- [HTTP dự đoán theo phút](gateway.json) và [hai lần gọi phản hồi](feedback.json), đã bỏ định danh.
- [Cửa sổ và sổ cái Verify](window.json), [trạng thái sau khôi phục](restoration.json).

Không đưa thông tin đăng nhập, dữ liệu thô, mã tài khoản, tệp SQLite hay log đầy đủ vào thư mục bằng chứng.
