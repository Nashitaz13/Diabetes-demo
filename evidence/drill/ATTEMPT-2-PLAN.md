# Lượt 2 - đổi thời điểm gửi

Lượt 1 chốt bằng chứng rỗng trong policy 2. API cho thấy hai cửa sổ policy 1 đã chốt 2.496 + 504 ca khớp thời gian của lô chính. Lượt 2 giữ nguyên dataset, số ca, dịch chuyển, recipe small, giới hạn nhãn và toàn bộ ngưỡng. Dùng SQLite riêng khi phát lại. Không đổi trạng thái nền tảng ngoài thao tác ứng dụng và giữ cả hai log.

Gửi ngay sau phút 03, 18, 33 hoặc 48 UTC, tương ứng với khoảng 2 phút cuối của cửa sổ 300 giây mà policy 2 có thể chốt trước policy 1. Khi cửa sổ policy 2 kết thúc, grace 60 giây của hai policy giống nhau. Mốc policy 1 kế tiếp kết thúc sau policy 2 một phút. Lô 3.000 ca mất 69 giây trong lượt 1. Lượt 2 dùng lại cùng 3.000 hồ sơ để chỉ kiểm tra khác biệt về phân bổ cửa sổ. Mỗi dự đoán mới nhận ID riêng.
