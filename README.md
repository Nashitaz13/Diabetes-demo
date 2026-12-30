# Theo dõi tái nhập viện trong 30 ngày

Ứng dụng demo **độc lập hoàn toàn** minh họa việc tích hợp với nền tảng [MLOps PaaS](https://github.com/Viet-Hoang-2005/MLOps-paas-system) qua HTTP API. Ứng dụng không phụ thuộc vào mã nguồn repo MLOps PaaS, hỗ trợ cấu hình kết nối (Local hoặc Production HTTPS) trực tiếp trên giao diện Web và hỗ trợ tải lên CSV chạy Batch Replay ngay trên trình duyệt.

Ứng dụng chỉ dùng dữ liệu UCI đã ẩn danh, chưa có người dùng thật và không dùng để ra quyết định lâm sàng.

| Tệp | Vai trò |
| --- | --- |
| `app.py` | Ứng dụng web Flask (`/`, `/monitor`, `/replay`, `/settings`) và SQLite |
| `preprocessing.py`, `features.py` | Kiểm tra 19 trường UCI, tiền xử lý thành 20 đặc trưng và chia phân vùng Replay độc lập |
| `settings_store.py`, `secret_box.py` | Lưu cấu hình trong SQLite và mã hóa xác thực mật khẩu / API Key bằng khóa cục bộ `.key` |
| `platform_api.py` | Gọi API dự đoán (Gateway), danh sách Project, Inbox nhãn và trạng thái CT (Control Plane) |
| `replay_runner.py`, `replay.py` | Lõi phát lại dữ liệu chạy nền cho trang `/replay` và CLI `replay.py` |
| `smoke_api.py`, `verify_api.py` | Kiểm tra với API và artifact thật (độc lập, không cần repo MLOps PaaS) |
| `Dockerfile` | Đóng gói chạy độc lập trong container |

## Các trang trên ứng dụng

| Đường dẫn | Chức năng |
| --- | --- |
| `/` | Danh sách hồ sơ theo dõi sau xuất viện (tách riêng theo Project đang chọn) và form nhập hồ sơ mới |
| `/monitor` | Theo dõi vòng đời Continuous Training (Verify → Trigger → Training → Build → Staging → Gate → Cutover) và đồng bộ nhãn. Dùng `/monitor?replay=1` để xem bằng chứng offline |
| `/replay` | Tải lên tệp `diabetic_data.csv` (UCI), thiết lập số ca / độ trễ / `--drill` / tự động đồng bộ nhãn và theo dõi tiến độ trực tiếp |
| `/settings` | Cấu hình địa chỉ Control Plane & Gateway (Local hoặc HTTPS), tài khoản chủ Project / API Key, tải Dropdown danh sách Project, kiểm tra kết nối 3 lớp và chỉnh tốc độ mô phỏng `FOLLOWUP_SECONDS` |

## Chạy ứng dụng độc lập

Chỉ cần Python 3.12 (không cần clone repo `MLOps-paas-system`, không bắt buộc tạo `.env`):

```powershell
python -m pip install -r requirements.txt
python -m flask --app app run --host 127.0.0.1 --port 8765
```

Hoặc chạy bằng Docker:

```powershell
docker build -t readmission-followup-demo .
docker run --rm -p 8765:8765 -v readmission-demo-data:/data readmission-followup-demo
```

Sau khi khởi chạy, mở <http://127.0.0.1:8765/settings>:
1. Nhập **Control Plane URL**, **Serving Gateway URL** (và **Dashboard Origin** nếu dùng môi trường Production).
2. Nhập **Email & Mật khẩu chủ Project** (để xem CT, tải danh sách Project và nộp nhãn) và/hoặc **API Key** (cho endpoint Private / chế độ chỉ dự đoán).
3. Bấm **Tải danh sách Project từ Control Plane** → chọn Model Project (ví dụ `Diabetes-Logreg`) → bấm **Kiểm tra kết nối** → bấm **Lưu cấu hình**.

> Mật khẩu và API Key được mã hóa xác thực (`enc:v1:...`) bằng khóa 256-bit cục bộ (`demo.sqlite3.key`) trước khi lưu vào SQLite và không bao giờ hiển thị lại giá trị gốc ra trình duyệt.

## Phát lại dữ liệu (Web và CLI)

- **Trên Web:** Mở <http://127.0.0.1:8765/replay>, tải lên tệp `diabetic_data.csv`, chọn số hồ sơ, độ trễ nhãn, bật/tắt `--drill` (mô phỏng suy giảm khái niệm) và bấm **Bắt đầu phát lại**. Tệp CSV sau khi tải lên được lưu lại để tái sử dụng cho các lượt chạy sau.
- **Qua CLI (`replay.py`):** Sau khi đã lưu cấu hình trên `/settings`, `replay.py` tự động đọc cấu hình và tệp CSV đã lưu từ SQLite:

```powershell
python replay.py predict --count 500 --align 180 --delay 60
python replay.py feedback --watch 360
python replay.py status
```

## Kiểm thử

```powershell
python -m pytest -q
python verify_api.py "<thư mục artifact Diabetes đã deploy>"
```

## Từ 19 trường lúc xuất viện đến 20 đặc trưng

`features.transform` kiểm tra dữ liệu rồi gọi `preprocessing.preprocess_uci_diabetes_data`. Thứ tự 20 cột cố định theo `FEATURE_ORDER`:

`time_in_hospital`, `num_lab_procedures`, `num_procedures`, `num_medications`, `number_diagnoses`, `gender`, `age`, `admission_source_id`, `medical_specialty`, `primary_diagnosis`, `max_glu_serum`, `A1Cresult`, `insulin`, `change`, `diabetesMed`, `medicare`, `medicaid`, `had_emergency`, `had_inpatient_days`, `had_outpatient_days`.
