# Bằng chứng diễn tập CT Live

- Mỗi `PLAN.md` hoặc `ATTEMPT-*-PLAN.md` chốt điều kiện trước lượt tương ứng.
- `offline-design.json` ghi cách chọn cường độ trên tập Validation. `batch-offline.json` đối chiếu nhãn gốc và nhãn mô phỏng trên cùng 3.000 dự đoán.
- Log `attempt-*-replay.jsonl` lưu mã dự đoán và phiên bản rút gọn. Các timeline ghi mốc UTC theo API và các lần nộp nhãn. API trả tổng Inbox theo Project, nên ảnh chụp có thể gồm nhãn của episode trước.
- `attempt-1-windows.json` ghi hiện tượng cửa sổ chồng nhau. `attempt-2-build.json` ghi TrainJob đã hoàn tất và lỗi image packager.