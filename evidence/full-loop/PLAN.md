# Phép thử chức năng CT Live — kế hoạch trước khi phát lô

Mục đích là kiểm tra chuỗi vận hành thêm một lần, tách khỏi ba lượt diễn tập. Dùng lại 3.000 hồ sơ, nguồn snapshot, recipe Diabetes profile small, chia pool 60/20/20, cửa sổ 300 giây và độ trễ outcome 60 giây. Quy tắc gán outcome vẫn là 1 cho ca không có lượt nội trú trước đó và có ít nhất 16 loại thuốc. Các ca khác giữ nhãn gốc. Giữ nguyên delta_harm 0,06, delta_keep 0,02, tau_disagree 0,05 và cả bốn điều kiện Gate. Chỉ đổi hai cỡ mẫu của Verify từ 96 + 128 sang **219 + 293**, gần cùng tỷ lệ, tổng 512.

## Lực thống kê

Dùng trực tiếp `newcombe` từ repo, cố định tham chiếu 3.158 lỗi/8.411 ca. Với mỗi n, tìm số lỗi nhỏ nhất k sao cho cận dưới lớn hơn 0,06. Lực có điều kiện bằng xác suất nhị thức P(X ≥ k). Hai giả định sai số đích là tham chiếu + 0,155 và 1.589/3.000 (sai số của lô đã đo ngoại tuyến). Đây là xấp xỉ theo mẫu ngẫu nhiên, có điều kiện vào tham chiếu và đủ hai lớp. Nó chỉ xét điều kiện cận dưới, không gộp chờ nhãn, quy tắc xét đợt hai, phụ thuộc theo bệnh nhân hoặc các lỗi vận hành.

| n Verify lũy kế | k tối thiểu | Lực với +15,5 điểm | Lực với 1.589/3.000 |
| ---: | ---: | ---: | ---: |
| 96 | 52 | 45,40% | 44,78% |
| 219 | 110 | 81,68% | 81,05% |
| 224 | 113 | 80,15% | 79,47% |
| 350 | 171 | 94,77% | 94,44% |
| 448 | 217 | 97,73% | 97,54% |
| 512 | 246 | 98,95% | 98,85% |
| 600 | 286 | 99,63% | 99,59% |

Với 3.000 ca, kỳ vọng 1.800 Verify, 600 Train, 600 Gate. Giữ mục tiêu tối thiểu Train 200/20 nhãn dương, Gate 300/25. Dự trù quota tự động 220 Train và 330 Gate. Số ca tối thiểu theo kỳ vọng cho ba pool, dùng các quota, là max(512/0,6, 220/0,2, 330/0,2) = 1.650. Chọn giữ 3.000 ca vì phân pool là ngẫu nhiên. Hai xác suất thiếu pool Train/Gate theo nhị thức lần lượt khoảng 3,3×10⁻⁸⁴ và 2,6×10⁻⁴⁰. Tổng nhãn quan sát được có thể thấp hơn 512 nếu B4 chốt ở đợt đầu.

## Trình tự và điểm dừng

1. Kiểm mã image Gate, serving và packager. Build riêng từ artifact Champion với requirements Diabetes như đường Candidate. Chờ Build thành công trước khi phát lô.
2. Cấu hình revision, tính baseline và khép các serving period cũ đủ để tránh việc hai policy nhận cùng cửa sổ. Gửi lô qua Champion URL. Ghi mốc và mẫu nhãn đã nhận.
3. Theo dõi Verify, xác nhận suy giảm, Train/Gate, Training, Build, staging và Gate. Nếu Gate đạt, duyệt với quyền chủ Project, gọi lại đúng URL và cùng hồ sơ, rồi so lỗi hai bản trên 500 ca dịch chuyển mới tách bệnh nhân. Nếu Gate từ chối, báo từng điều kiện C1–C4 và gọi lại URL kiểm tra Champion. HOLD hoặc Gate từ chối là kết quả cuối. Chỉ thử tiếp khi có lỗi vận hành, tối đa hai lần khôi phục hoặc thử lại, đều ghi log. Không đổi ngưỡng.
