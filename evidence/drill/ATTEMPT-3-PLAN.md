# Lượt 3 — image packager và episode riêng

Lượt 2 chốt 3.000 ca, xác nhận suy giảm, nhận nhãn Train/Gate và huấn luyện xong. Build dừng vì image packager cũ thiếu `write_pytorch_cpu_requirements`, một hàm có trong mã nguồn hiện tại. Kiểm tra hàm trong image mới build từ cùng checkout và lưu image trước để hoàn lại tag sau ca chạy. Repo được giữ nguyên.

Mở episode mới trên cùng revision đã publish để áp dụng lại trần một job. Trước khi mở, quản trị viên tạm tắt Live CT của gói dành riêng cho tài khoản demo để vòng đối soát đóng các serving period cũ. Bật lại gói này sau khi worker đã rà đủ một chu kỳ. Các quyền khác và tài khoản ngoài demo giữ nguyên.

Giữ nguyên 3.000 hồ sơ, outcome mô phỏng, ngưỡng B4/Gate, hạn mức nhãn, profile CPU small và duyệt thủ công. Dùng SQLite riêng. Dùng log mới để phân biệt lượt 3 với hai lượt trước, kể cả khi kết quả là Gate từ chối hoặc lỗi vận hành.
