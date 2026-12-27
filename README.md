# Theo dõi tái nhập viện trong 30 ngày

Ứng dụng demo của khóa luận, đứng ngoài nền tảng [MLOps PaaS](https://github.com/Viet-Hoang-2005/MLOps-paas-system) và chỉ gọi nền tảng qua API. Ứng dụng gửi hồ sơ lúc xuất viện để lấy dự đoán của mô hình Diabetes-Logreg, theo dõi kết quả sau 30 ngày mô phỏng, rồi gửi nhãn về cho vòng Continuous Training.

Đây là bản minh họa chạy trên máy cá nhân. Ứng dụng chỉ dùng dữ liệu UCI đã ẩn danh, chưa có người dùng thật và không dùng để ra quyết định lâm sàng. Khóa luận mô tả ứng dụng ở mục 4.7 và kết quả thử ở mục 6.3.2.

| Tệp | Vai trò |
| --- | --- |
| `app.py` | Giao diện web và SQLite |
| `platform_api.py` | Gọi API dự đoán, Inbox nhãn và trạng thái CT |
| `features.py` | Kiểm hồ sơ, đổi 19 trường thành 20 đặc trưng bằng hàm chuẩn bị dữ liệu của mô hình |
| `replay.py` | Gửi lô dự đoán và nhãn đến trễ |
| `smoke_api.py`, `verify_api.py` | Kiểm tra với API và artifact thật |
| `evidence/` | Bằng chứng các lượt chạy, một số lượt dùng phiên bản giao diện trước |

## Theo dõi và giám sát

Ở `/`, nhân viên nhập hồ sơ lúc xuất viện. Danh sách ưu tiên ca đến hạn chưa có kết quả, tiếp đến ca chưa đến hạn và cuối cùng là ca đã xử lý. Trong mỗi nhóm, điểm cao hơn đứng trước. Chọn **Xếp theo điểm nguy cơ** để xem toàn bộ theo điểm. Đồng hồ mô phỏng bắt đầu từ 0 giờ ngày mở ứng dụng với SQLite mới. Ngày xuất viện lấy theo đồng hồ này, hạn theo dõi sau đúng 30 ngày mô phỏng. Khi mở lại, đồng hồ tiếp tục từ hồ sơ mới nhất và tính tối đa 30 ngày cho khoảng nghỉ. Dùng tệp SQLite mới khi đổi tốc độ. Mã HS do SQLite cấp. Mở mã này để xem mã dự đoán. Hồ sơ cũ thiếu ngày xuất viện hiển thị “—”.

`FOLLOWUP_SECONDS` mặc định là 60 giây cho 30 ngày mô phỏng. Có thể ghi nhận tái nhập viện ngay. Chỉ xác nhận không tái nhập viện sau khi đủ hạn. Nếu không liên lạc được, ứng dụng lưu tình trạng này và không gửi nhãn. Việc đồng bộ cả hai loại nhãn cần đủ hạn và có yêu cầu còn hiệu lực trong Inbox. Có thể sửa kết quả nhập tay trước khi gửi, kể cả khi đã chọn không liên lạc được. Trong lúc đối soát và sau khi gửi, ứng dụng khóa kết quả. Nếu yêu cầu đã hết hạn, lần đồng bộ sẽ đánh dấu hồ sơ và giữ nhãn tại ứng dụng. Nhãn nhập tay gửi theo đúng mã yêu cầu và mã mục Inbox. Lô dùng API gửi hàng loạt và thời gian riêng theo `--delay`. Dùng SQLite riêng cho lô và đặt cùng tốc độ nếu xem ngày mô phỏng.

Tên nguồn nhập viện dựa trên cột `admission_source_id` trong [IDs_mapping.csv của UCI](https://archive.ics.uci.edu/ml/machine-learning-databases/00296/dataset_diabetes.zip). Giao diện dịch nhãn, còn giá trị gửi đi giữ nguyên.

Xem [kế hoạch kiểm tra API thật](SMOKE-API-THAT.md), [kịch bản thử với người dùng](THU-NGUOI-DUNG.md) và [lượt rà soát của AI](evidence/user-trial/README.md).

Ở `/giam-sat`, người vận hành xem từng bước bảo trì và đồng bộ nhãn. Mở `/giam-sat?replay=1` khi không có nền tảng. Trang này chỉ đọc `evidence/full-loop/summary.json`, không gọi API, không gửi nhãn. Hai trang dùng chung ứng dụng loopback, chưa phân quyền theo vai trò.

## Chạy app

Cần Python 3.12, `uv`, mã nguồn MLOps PaaS và một Project Diabetes-Logreg trên Docker local. Clone repo nền tảng cạnh thư mục này, vì `features.py` dùng lại hàm chuẩn bị dữ liệu ở đó:

```powershell
git clone https://github.com/Viet-Hoang-2005/MLOps-paas-system.git ../MLOps-paas-system
```

Sau đó chạy từ thư mục này:

```powershell
uv venv --python 3.12; uv pip install -r requirements.txt
.venv/Scripts/python.exe -m flask --app app run --host 127.0.0.1 --port 8765
```

Mở <http://127.0.0.1:8765>. Đặt biến môi trường trong shell trước khi khởi chạy. `.env.example` liệt kê tên biến. Ứng dụng đọc từ môi trường tiến trình.

| Biến | Cách dùng |
| --- | --- |
| `MLOPS_PROJECT_ID` | ID Project do chủ Project lấy từ Dashboard. |
| `MLOPS_REPO` | Thư mục repo MLOps. Nếu bỏ trống, app tìm `MLOps-paas-system` rồi `MLOps-nids-system` ở thư mục cạnh đây. |
| `MLOPS_GATEWAY_URL`, `MLOPS_CONTROL_URL` | Mặc định `http://127.0.0.1:5001` và `http://127.0.0.1:8000`. Chỉ dùng địa chỉ loopback. |
| `MLOPS_API_KEY` | Tùy chọn cho predict riêng tư. Nếu thiếu, app có thể dùng JWT của chủ Project để predict. |
| `MLOPS_OWNER_EMAIL`, `MLOPS_OWNER_PASSWORD` | Tài khoản demo sở hữu Project. Dùng để đọc CT và nộp nhãn. Login gửi Origin mặc định của Dashboard local `http://localhost:5173`. |
| `DIABETES_CSV` | Đường dẫn CSV UCI đã ẩn danh trên máy, dùng cho phát lại. |
| `DEMO_DB` | Tùy chọn. Mặc định `demo.sqlite3` cạnh mã nguồn. Dùng cùng tệp cho web và lệnh phát lại. Dùng tệp riêng cho mỗi Project. |

## Lô dự đoán và nhãn đến trễ

Bật CT Live trước. Chọn `--count` theo số mẫu của policy và `--align` theo độ dài cửa sổ nếu cần tránh chia lô ở ranh giới UTC. Ví dụ cho cửa sổ 500 dòng, 180 giây:

```powershell
.venv/Scripts/python.exe replay.py predict --count 500 --align 180 --delay 60
.venv/Scripts/python.exe replay.py feedback --watch 360
.venv/Scripts/python.exe replay.py status
```

Lệnh `predict` dùng tập Replay tách theo bệnh nhân bằng quy trình gốc với seed 445. Mặc định gửi tối đa bốn yêu cầu song song. Mỗi hồ sơ đi qua cùng kiểm tra và Champion URL như form. App lưu mã dự đoán, thời điểm và outcome trong SQLite. Lệnh `feedback` hoặc nút **Đồng bộ nhãn đã có** chỉ gửi outcome đã đến hạn và đang có trong Inbox. Trạng thái CT đọc từ API. Số nhãn trên giao diện là số mục Live Inbox của Project, gồm các đợt trước nếu Project đã được sử dụng. Khi một lô gửi dở do lỗi mạng, kiểm tra số dòng đã ghi trước khi chạy lại. Mỗi lượt predict mới tạo mã mới.

## Diễn tập có dịch chuyển

Sau khi chuẩn bị revision Live theo [kế hoạch diễn tập](evidence/drill/PLAN.md), chạy một lượt `replay.py predict --drill --count 3000 --align 300 --delay 60`, rồi chạy `replay.py feedback --watch 600`. Dùng SQLite riêng cho lượt này. Cờ `--drill` chỉ đổi outcome của nhóm đã định và giữ nguyên hồ sơ gửi Champion. Giao diện phân biệt lượt suy giảm mô phỏng với kết quả RQ1. Nếu hai policy vẫn sinh cửa sổ chồng nhau như trong lượt 1, xem cách chọn giờ gửi ở [kế hoạch lượt 2](evidence/drill/ATTEMPT-2-PLAN.md). Lịch gửi của lượt 2 dùng `--align 900 --align-offset 180`. Mỗi episode có thể dùng một job theo cấu hình demo. Kiểm tra đã mở episode mới trước khi thử lại một lượt có job hoàn tất.

## Chuẩn bị nền tảng

- Chủ Project có thể upload mô hình đã hiệu chuẩn, Build, Register và Deploy. Sau đó dùng Dataset và Continuous Training để cấu hình baseline, revision Live và recipe Diabetes. Recipe cần một Training Job Workspace đã hoàn thành. Chế độ duyệt thủ công cho phép chủ Project quyết định chuyển phiên bản sau Gate.
- Quản trị viên gán gói hỗ trợ Live CT và cấp quyền tải dataset, chạy scoring và các quyền CT cần thiết. Quyền `ct.auto_cutover` chỉ cần khi chọn tự động. App dùng API với tư cách chủ Project và không tự cấp quyền.
- `compose.demo.yml` là override cho stack riêng. Chạy cùng Compose của repo, với `-p mlops-demo --profile ct`. Khi tái lập, dùng tên mạng riêng, MinIO nội bộ `http://minio:9000`, URL MinIO phía host `http://localhost:9000`, vùng `us-east-1`, Redpanda `redpanda:9092` và Control Plane nội bộ `http://control-plane:8000`. Đặt thông tin MinIO, webhook và scoring riêng trong môi trường shell. Tài khoản đăng ký với email giả thuộc `example.com`, OTP đi qua console của stack demo. Dừng stack dùng chung trước nếu trùng cổng và khởi động lại sau khi diễn tập. Với stack demo đã tạo, dùng `docker compose -p mlops-demo start` để dùng lại container và volume hiện có. Dùng tài khoản demo đã đăng ký để khởi chạy app.

## Kiểm thử

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe verify_api.py '<thư mục artifact Diabetes đã deploy>'
```

Lệnh thứ hai cần `model.joblib`, `calibration.json`, `label_mapping.json` từ đúng artifact đã deploy. Chỉ mở artifact đáng tin cậy. Kết quả được đối chiếu theo xác suất lớp 1 sau hiệu chuẩn và nhãn theo ngưỡng của model.

App chỉ phục vụ trên loopback. SQLite chứa mã dự đoán, phiên bản và outcome. Hồ sơ thô không được giữ lại. Miền kiểm tra đầu vào dựa trên các giá trị quan sát trong CSV UCI. Trường `?` được chấp nhận ở những cột có quy ước dữ liệu khuyết. Bản ghi người dùng bổ sung ngoài tập UCI phải giữ nguyên mục đích minh họa.

## Từ 19 trường lúc xuất viện đến 20 đặc trưng

`features.transform` kiểm tra dữ liệu rồi gọi `preprocess_uci_diabetes_data` của mô hình. Bảng theo thứ tự `FEATURE_ORDER`.

| Trường UCI | Đặc trưng |
|---|---|
| `time_in_hospital` | `time_in_hospital` |
| `num_lab_procedures` | `num_lab_procedures` |
| `num_procedures` | `num_procedures` |
| `num_medications` | `num_medications` |
| `number_diagnoses` | `number_diagnoses` |
| `gender` | `gender` |
| `age` | `age` |
| `admission_source_id` | `admission_source_id` |
| `medical_specialty` | `medical_specialty` |
| `diag_1` | `primary_diagnosis` |
| `max_glu_serum` | `max_glu_serum` |
| `A1Cresult` | `A1Cresult` |
| `insulin` | `insulin` |
| `change` | `change` |
| `diabetesMed` | `diabetesMed` |
| `payer_code` | `medicare` (MC) và `medicaid` (MD) |
| `number_emergency` | `had_emergency` |
| `number_inpatient` | `had_inpatient_days` |
| `number_outpatient` | `had_outpatient_days` |

Ba trường số lần sử dụng dịch vụ ở cuối bảng chuyển thành 1 nếu lớn hơn 0, còn lại bằng 0.
