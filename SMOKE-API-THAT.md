# Kiểm tra tám ca với API Docker

**Lượt 26/12/2026 đạt 7/8 ca.** Xem [biên bản](evidence/smoke-live/README.md). Chỉ thực hiện sau khi người dùng cho phép tạm dừng `encantado` và xác nhận phép chạy RQ2 đã xong. Các kiểm thử với nền tảng giả và ảnh giao diện chưa chứng minh bản này tương thích với API thật.

Dự trù 20–40 phút nếu các container và Champion cũ còn sẵn. Thời gian phụ thuộc mốc cửa sổ và hạn Verify. Script chờ tối đa 20 phút để chọn hai mục rồi tối đa 30 phút để mục thứ hai hết hạn. Nếu thiếu điều kiện, ghi “chưa kiểm”, không tự sửa giờ, ngưỡng, quota hay chính sách.

## Chuẩn bị và chuyển stack

Dùng PowerShell tại `demo-app`. Cần stack `mlops-demo` đã dựng riêng theo README, container phục vụ đúng Champion, Project Diabetes dành riêng cho kiểm thử, CT Live với episode đang mở và đủ ngân sách. Dùng môi trường đã cấu hình theo README, trỏ `MLOPS_REPO` và `DIABETES_CSV` tới mã nguồn và bộ UCI. Dùng tài khoản chủ Project thử nghiệm. Không đưa thông tin đăng nhập vào lệnh hoặc nhật ký.

Ghi bản image, phiên bản Champion, policy, cửa sổ và tình trạng bản sửa validation trước khi chạy. Xác nhận không có tiến trình gửi nhãn khác, không có lượt bảo trì đang chạy. Phép thử ghi dự đoán thật và tiêu một đơn vị Verify. Không dùng Project của RQ1 hoặc RQ2.

```powershell
docker compose ls --all
docker ps -a --format 'table {{.Names}}  {{.Image}}  {{.Status}}  {{.Ports}}'
$old = @(docker ps -q --filter 'label=com.docker.compose.project=encantado' --filter 'name=^/encantado-')
$demo = @(docker ps -aq --filter 'label=com.docker.compose.project=mlops-demo')
if (!$old.Count -or !$demo.Count) { throw 'Kiểm tra tên stack và trạng thái ban đầu.' }
$save = Join-Path $env:TEMP ("demo-old-" + [guid]::NewGuid() + ".txt")
$old | Set-Content -Encoding ascii $save
$save
```

Giữ đường dẫn vừa in để khôi phục nếu mất phiên shell. Chỉ tiếp tục khi stack demo đang dừng. Một số runtime có cùng nhãn Compose với stack cũ. Bộ lọc tên giữ nguyên các runtime ấy. Nếu runtime demo đã chạy, giữ nguyên và để trống biến `$runtime`. Kiểm tra các container phục vụ tạo ngoài Compose bằng nhãn và mạng. Chỉ chọn đúng runtime của Champion demo. Nếu chưa xác minh được chủ sở hữu, dừng tại đây. Không chạm container `rq2-*`, không đổi tag image, không xóa container hay volume.

```powershell
docker stop $old
if ($LASTEXITCODE) { throw 'Dừng kiểm thử và khôi phục.' }
docker compose -p mlops-demo start
# Nếu runtime nằm ngoài Compose, nhập tên đã xác minh. Bỏ trống nếu không cần.
$runtime = Read-Host 'Tên container Champion demo ngoài Compose'
if ($runtime) { docker start $runtime }
docker compose -p mlops-demo ps
.venv/Scripts/python.exe replay.py status
```

Đợi dịch vụ sẵn sàng. Đối chiếu trạng thái Live và phiên bản với cấu hình đã ghi. Nếu thiếu dịch vụ, sai phiên bản hoặc không xác thực được, chuyển thẳng tới phần khôi phục.

## Chạy một lần

Ví dụ dưới dùng cửa sổ 300 giây và 3.000 hồ sơ theo cấu hình nghiệm thu. Kiểm tra lại cấu hình trước khi chạy. Lô dùng nhãn UCI gốc, không bật diễn tập suy giảm. Không chạy `replay.py feedback` song song hay sau đó với tệp này. Tệp lô chỉ làm nguồn đọc cho script, không phản ánh việc gửi từ cơ sở dữ liệu tạm.

```powershell
$dir = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("demo-check-" + [guid]::NewGuid()))
$env:DEMO_DB = Join-Path $dir.FullName 'batch.sqlite3'
.venv/Scripts/python.exe replay.py predict --count 3000 --seed 445 --align 300 --delay 60 --workers 2 > (Join-Path $dir.FullName 'batch.log')
if ($LASTEXITCODE) { throw 'Lô dở dang. Khôi phục, không phát lại tự động.' }
.venv/Scripts/python.exe smoke_api.py --live-demo --batch $env:DEMO_DB | Tee-Object -FilePath (Join-Path $dir.FullName 'checks.txt')
$LASTEXITCODE
```

Flask xử lý biểu mẫu trong tiến trình qua test client. Các lệnh dự đoán, đọc Inbox, gửi nhãn và đối soát ngân sách đều gọi HTTP thật. Script lấy hai dự đoán đã đủ hạn trong lô do Verify chọn, sao chép mã và thời hạn gốc vào hai SQLite tạm rồi nhập kết quả UCI qua route của app. Không tự chọn mục ngoài Inbox. Không cần huấn luyện hoặc chạy Gate.

| Ca | Thao tác | Dấu hiệu đạt |
|---|---|---|
| 1 | Nhập mẫu hợp lệ | Có mã dự đoán, điểm trong [0, 1] và phiên bản |
| 2 | Gọi thẳng Gateway với số ngày nằm viện âm | HTTP 422 nếu đã triển khai validation. Nếu chưa, ghi phiên bản và kết quả thực tế, không tính đạt |
| 3 | Ghi tái nhập viện sớm | SQLite lưu 1, đồng bộ gửi 0 |
| 4 | Ghi nhãn âm sớm | HTTP 422, kết quả còn trống |
| 5 | Chọn không liên lạc được | Có cờ mất liên lạc, không có nhãn âm |
| 6 | Đồng bộ một kết quả đủ hạn | Đúng mã dự đoán, mục, cửa sổ và Verify. Ngân sách dùng và sổ cái cùng tăng 1 |
| 7 | Gửi lại đúng mục và khóa, đồng bộ lại | Không tăng ngân sách lần hai |
| 8 | Chờ mục còn lại hết hạn thật rồi đồng bộ | Không gửi, nhãn còn trong SQLite, ngân sách không đổi |

Mã thoát 0 mới xác nhận đủ tám ca. Ghi kết quả từng ca, giờ và lỗi đã bỏ thông tin nhạy cảm. Không công bố SQLite, nhật ký thô hay bí mật.

## Khôi phục kể cả khi lỗi

```powershell
if ($runtime) { docker stop $runtime }
docker compose -p mlops-demo stop
$old = @(Get-Content -LiteralPath $save)
docker start $old
docker compose -p encantado ps
$running = @(docker ps -q --filter 'label=com.docker.compose.project=encantado' --filter 'name=^/encantado-')
Compare-Object $old $running
```

Nếu mở shell mới, đặt lại `$save` bằng đường dẫn đã lưu và `$runtime` bằng đúng tên đã khởi động. Kiểm tra danh sách không chênh lệch, chờ các dịch vụ có healthcheck báo khỏe và mở lại giao diện cũ. Đóng shell thử nghiệm để bỏ biến môi trường riêng. Nếu có lỗi, giữ nguyên volume và ghi dịch vụ chưa phục hồi.


## Chạy lại ca số âm sau khi merge #235

Ngày 26/12/2026 (UTC+7), tại commit `91af274bb2d8af30fdd06c29dad7e1fcef4e3202`, Gateway trả **HTTP 422** cho `time_in_hospital = -1`, lý do `below_min`. Phản hồi không có xác suất hay mã dự đoán. Redpanda không ghi thêm sự kiện. Lượt kiểm tra riêng này giữ nguyên kết quả **7/8** của tám ca ban đầu.

### Môi trường và đối chứng

Dựng lại Gateway và ảnh nền ML từ mã đã merge. Dùng Packager để đóng gói bản sao chỉ đọc của Champion Diabetes Logistic Regression đã hiệu chuẩn cùng `models/diabetes-logreg/artifacts/input_schema.rules.json`. SHA-256 của `model.joblib` là `df856553fc39712f00c72504ad23596301b3f8741de53d94236d7e528871008b`. Đã kiểm tra phiên bản hiệu chuẩn với mô hình và ánh xạ lớp.

Mọi yêu cầu dự đoán đều đi qua `POST /projects/{project_id}/champion/predict` trên Gateway tại `127.0.0.1:45879` tới worker ML. PostgreSQL tạm cung cấp các view tối thiểu để Gateway tra cứu dự án công khai và phiên bản đang triển khai. Không chạy toàn bộ Control Plane hay Redis. Redpanda riêng dùng một phân vùng. Không gọi trực tiếp worker hoặc sử dụng stack đang chạy.

Với cùng hồ sơ `features.SAMPLE` qua `transform`, cả API dùng bản sao MLflow của Champion cũ trên runtime vừa dựng và API dùng ảnh mới đều trả **200**. Xác suất lớp dương của cả hai bằng **0.11194333141900364**, trùng với phép tính từ artifact đã hiệu chuẩn và [kết quả API cũ đã lưu](evidence/artifact-parity.json).

### Kết quả trên ảnh mới

Mỗi ca chỉ thay đổi một trường của hồ sơ hợp lệ. Số ngày nằm viện phải là số nguyên từ 1 đến 14.

| Thay đổi | HTTP | Cột | Lý do |
| --- | --- | --- | --- |
| −1 ngày | 422 | `time_in_hospital` | `below_min` |
| 15 ngày | 422 | `time_in_hospital` | `above_max` |
| 3,5 ngày | 422 | `time_in_hospital` | `invalid_type` |
| Mức `Unknown` | 422 | `insulin` | `unknown_level` |
| Bỏ cột số ngày nằm viện | 422 | `time_in_hospital` | `missing` |

Cả năm phản hồi chỉ báo cột và lý do. Topic `rules-final-predictions` có 2 sự kiện sau hai yêu cầu đối chứng hợp lệ, vẫn là 2 sau ca −1 và sau cả năm ca lỗi.

**Replay có 0/200 hồ sơ bị từ chối.** Dùng dữ liệu thật từ `diabetic_data.csv`, tiền xử lý theo demo, lấy phần Replay bằng `calibration_partitions` với seed 445 rồi xáo trộn với cùng seed. Cả 200 hồ sơ đầu tiên đều qua `transform`, không bỏ qua hồ sơ nào. Gateway trả 200 cho cả 200 yêu cầu. Tổng cộng 202 sự kiện có khóa và `prediction_id` khớp với 202 phản hồi thành công. Kết quả chỉ bao phủ mẫu này.

Đã dọn container, mạng, ảnh Docker và tệp tạm của lượt chạy. Đối chiếu theo ID xác nhận **16/16 container ban đầu vẫn chạy**.
