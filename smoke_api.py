"""Opt-in test against the isolated local Diabetes Project. See SMOKE-API-THAT.md."""
import argparse
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from app import create_app, database, now
from features import SAMPLE, transform
from platform_api import Platform, PlatformError
from settings_store import load_settings


def check(ok, message):
    if not ok:
        raise SystemExit("DỪNG: " + message)


def run(client, batch, folder):
    overview = client.ct("overview")
    check(overview.get("mode") == "live" and overview.get("episode_active"), "Cần episode Live đang mở.")
    episode = overview["episode_key"]

    def budget():
        data = client.ct("label-budgets", {"episode_key": episode})["results"][0]["pools"]["verify"]
        return data["used"], data["ledger_used"]

    def web(name):
        return create_app({"DATABASE": folder / name, "PLATFORM": lambda: client, "FOLLOWUP_SECONDS": 60}).test_client()

    def case(browser, key):
        with database(browser.application) as db:
            return db.execute("SELECT * FROM cases WHERE id = ?", (key,)).fetchone()

    def sync(browser):
        response = browser.post("/ct/feedback")
        check(response.status_code == 200, "Không đồng bộ được Inbox.")
        return response.json["accepted"]

    first = web("manual.db")
    check(first.post("/predict", data=SAMPLE).status_code == 303, "Không dự đoán được.")
    row = case(first, 1)
    check(row["prediction_id"] and row["version"] and 0 <= row["probability"] <= 1, "Thiếu kết quả.")
    print("1 Đạt · Có mã dự đoán, điểm và phiên bản", row["version"][:8])
    validation = False
    try:
        client.predict(transform(SAMPLE) | {"time_in_hospital": -1})
    except PlatformError as exc:
        if "HTTP 422 " not in str(exc):
            raise
        validation = True
    print("2 Đạt · HTTP 422" if validation else "2 Không đạt · Gateway nhận số ngày âm, kiểm tra bản validation.")
    check(first.post("/cases/1/outcome", data={"label": "1"}).status_code == 303, "Không lưu được nhãn dương.")
    check(case(first, 1)["outcome"] == 1 and now() < row["due"] and sync(first) == 0, "Nhãn dương sớm.")
    print("3 Đạt · Đã lưu, chưa gửi")
    check(first.post("/predict", data=SAMPLE).status_code == 303, "Không tạo được ca thứ hai.")
    check(first.post("/cases/2/outcome", data={"label": "0"}).status_code == 422
          and case(first, 2)["outcome"] is None, "Không chặn nhãn âm sớm.")
    print("4 Đạt · Từ chối nhãn âm sớm")
    check(first.post("/cases/2/outcome", data={"label": "unknown"}).status_code == 303, "Không lưu được tình trạng.")
    unknown = case(first, 2)
    check(unknown["unreachable"] and unknown["outcome"] is None, "Mất liên lạc bị gán nhãn.")
    print("5 Đạt · Không tạo nhãn âm")

    with closing(sqlite3.connect(batch.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        source = {r["prediction_id"]: r for r in db.execute(
            "SELECT * FROM cases WHERE outcome IS NOT NULL AND sent IS NULL AND unreachable IS NULL")}
    check(source, "Lô không có kết quả UCI chưa gửi.")
    timeout = time.monotonic() + 1200
    selected = []
    while len(selected) < 2:
        check(time.monotonic() < timeout, "Chưa có hai yêu cầu Verify phù hợp trong 20 phút.")
        selected = []
        page = 1
        while True:
            inbox = client.ct("labeling-inbox", {"status": "reserved", "purpose": "verify", "page_size": 100, "page": page})
            for item in inbox["results"]:
                record = source.get(item["prediction_id"])
                if (record and record["due"] <= now() and item["purpose"] == "verify"
                        and item["expires_at"] and datetime.fromisoformat(item["expires_at"]).timestamp() > time.time() + 20):
                    selected.append(item)
            if len(selected) >= 2 or page * inbox["page_size"] >= inbox["count"]:
                break
            page += 1
        if len(selected) < 2:
            time.sleep(5)

    def prepare(item, name):
        record = source[item["prediction_id"]]
        browser = web(name)
        with database(browser.application) as db, db:
            db.execute("""INSERT INTO cases(prediction_id, version, prediction, probability, threshold,
                          predicted_at, discharge, due) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", tuple(record[k] for k in
                       ("prediction_id", "version", "prediction", "probability", "threshold", "predicted_at", "discharge", "due")))
        check(browser.post("/cases/1/outcome", data={"label": str(record["outcome"])}).status_code == 303,
              "Không lưu được nhãn UCI đã đủ hạn.")
        return browser

    item, late = selected[:2]
    ready, held = prepare(item, "ready.db"), prepare(late, "held.db")
    before = budget()
    check(sync(ready) == 1 and case(ready, 1)["sent"], "Không gửi đúng một nhãn.")
    request = client.ct("label-requests/" + item["request_id"])
    check(request["purpose"] == "verify" and request["window_id"] == item["window_id"] and any(
        r["id"] == item["item_id"] and r["prediction_id"] == item["prediction_id"] and r["status"] == "revealed"
        for r in request["items"]), "Sai mục đích, mã dự đoán hoặc cửa sổ.")
    after = budget()
    check(after == (before[0] + 1, before[1] + 1), "Ngân sách hoặc sổ cái không tăng đúng một.")
    print("6 Đạt · Verify khớp mã dự đoán, mục và cửa sổ")
    receipt = client.send_item(item, str(case(ready, 1)["outcome"]))
    check(receipt["status"] == "revealed" and sync(ready) == 0 and budget() == after, "Trừ ngân sách trùng.")
    print("7 Đạt · Gửi lại cùng khóa, ngân sách không đổi")
    wait = (datetime.fromisoformat(late["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
    check(wait <= 1800, "Hạn thực tế còn hơn 30 phút, chưa kiểm ca 8.")
    time.sleep(max(0, wait) + 2)
    check(sync(held) == 0 and case(held, 1)["expired"] and not case(held, 1)["sent"]
          and case(held, 1)["outcome"] == source[late["prediction_id"]]["outcome"] and budget() == after,
          "Không giữ được nhãn quá hạn tại ứng dụng.")
    print("8 Đạt · Giữ nhãn hết hạn tại ứng dụng")
    check(validation, "Ca 2 chưa đạt.")


if __name__ == "__main__":
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--live-demo", action="store_true", required=True)
    args = parser.parse_args()
    check(args.batch.is_file(), "Thiếu SQLite của lô riêng.")
    db_path = Path(os.getenv("DEMO_DB") or Path(__file__).with_name("demo.sqlite3"))
    with TemporaryDirectory() as folder:
        run(Platform(load_settings(db_path)), args.batch, Path(folder))
