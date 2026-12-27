"""Loopback demo. SQLite stores only IDs, model output and outcomes."""
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, url_for

from features import CATEGORIES, DIAGNOSIS, NUMBERS, SAMPLE, InvalidRecord, option_label, transform
from platform_api import Platform, PlatformError


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def database(app):
    db = sqlite3.connect(app.config["DATABASE"], timeout=10)
    db.row_factory = sqlite3.Row
    return closing(db)


def simulated_time(app, stamp):
    origin = app.config["CLOCK_START"]
    elapsed = datetime.fromisoformat(stamp) - origin
    return app.config["CLOCK_DATE"] + elapsed * (30 * 86400 / app.config["FOLLOWUP_SECONDS"])


def submit_feedback(app, client, clock):
    """Keep manual outcomes bound to their original Inbox item. Replay uses bulk upload."""
    with database(app) as db:
        ready = {row["prediction_id"]: row for row in db.execute(
            """SELECT prediction_id, outcome, unreachable, request_item FROM cases
               WHERE outcome IS NOT NULL AND outcome_at <= ? AND sent IS NULL AND expired IS NULL""",
            (clock,),
        )}
    manual = any(row["unreachable"] == 0 for row in ready.values())
    rows, items, page = [], {}, 1
    while ready:
        inbox = client.ct("labeling-inbox", {"status": "all" if manual else "reserved", "page_size": 100, "page": page})
        for item in inbox["results"]:
            pid = item["prediction_id"]
            if pid in ready:
                items.setdefault(pid, []).append(item)
        if page * inbox["page_size"] >= inbox["count"]:
            break
        page += 1

    accepted = 0
    for pid, matches in items.items():
        case = ready[pid]
        label = str(case["outcome"])
        active = [item for item in matches if item.get("status", "reserved") == "reserved"
                  and item.get("expires_at") and datetime.fromisoformat(item["expires_at"]) > datetime.now(timezone.utc)]
        if case["unreachable"] is None:  # Batch outcomes come from replay.py.
            if active:
                rows.append({"prediction_id": pid, "label": label})
            continue
        with database(app) as db, db:
            if any(i.get("status") == "revealed" and i.get("true_label") == label for i in matches):
                db.execute("UPDATE cases SET sent = 1 WHERE prediction_id = ?", (pid,))
                continue
            if len(matches) != 1 or not active or (case["request_item"] and case["request_item"] != active[0]["item_id"]):
                db.execute("UPDATE cases SET expired = 1, request_item = NULL WHERE prediction_id = ?", (pid,))
                continue
            item = active[0]
            claimed = db.execute("""UPDATE cases SET request_item = ? WHERE prediction_id = ?
                                    AND outcome = ? AND sent IS NULL AND expired IS NULL
                                    AND (request_item IS NULL OR request_item = ?)""",
                                 (item["item_id"], pid, case["outcome"], item["item_id"]))
            if not claimed.rowcount:
                continue
        try:
            receipt = client.send_item(item, label)
            if receipt.get("item_id") != item["item_id"] or receipt.get("status") != "revealed":
                raise PlatformError("Chưa xác nhận được mục đã gửi. Hãy đồng bộ lại để đối soát.")
        except PlatformError:
            if datetime.fromisoformat(item["expires_at"]) > datetime.now(timezone.utc):
                raise
            with database(app) as db, db:
                db.execute("UPDATE cases SET expired = 1, request_item = NULL WHERE prediction_id = ?", (pid,))
            continue
        with database(app) as db, db:
            db.execute("UPDATE cases SET sent = 1 WHERE prediction_id = ?", (pid,))
        accepted += 1
    if not rows:
        return {"accepted": accepted, "duplicate": 0, "late": 0, "invalid": 0, "not_found": 0}
    result = client.upload(rows)
    rejected = {e["prediction_id"] for e in result.get("errors", []) if e["code"] != "duplicate"}
    sent = [(row["prediction_id"],) for row in rows if row["prediction_id"] not in rejected]
    # Inbox caps its error list, so only mark rows when every rejection is accounted for.
    late = [(e["prediction_id"],) for e in result.get("errors", []) if e["code"] == "late"]
    if late:
        with database(app) as db, db:
            db.executemany("UPDATE cases SET expired = 1 WHERE prediction_id = ?", late)
    if result["accepted"] + result["duplicate"] == len(sent):
        with database(app) as db, db:
            db.executemany("UPDATE cases SET sent = 1 WHERE prediction_id = ?", sent)
    result["accepted"] += accepted
    return {key: result[key] for key in ("accepted", "duplicate", "late", "invalid", "not_found")}


def score_features(app, client, features, outcome=None, outcome_at=None):
    result = client.predict(features)
    fields = ("prediction_id", "model_version_id", "prediction")
    if any(key not in result for key in fields):
        raise PlatformError("Phản hồi dự đoán thiếu trường bắt buộc.")
    prediction = str(result["prediction"])
    probability = result.get("positive_class_probability")
    stamp = now()
    discharge = datetime.fromisoformat(stamp)
    due = outcome_at or (discharge + timedelta(seconds=app.config["FOLLOWUP_SECONDS"])).isoformat()
    with database(app) as db, db:
        db.execute(
            """INSERT INTO cases (prediction_id, version, prediction, probability, threshold, predicted_at, outcome, outcome_at, discharge, due)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (result["prediction_id"], result["model_version_id"], prediction, probability,
             result.get("decision_threshold"), stamp, outcome, outcome_at,
             simulated_time(app, stamp).isoformat(timespec="seconds"), due),
        )
    return result


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        DATABASE=os.getenv("DEMO_DB") or Path(__file__).with_name("demo.sqlite3"),
        FOLLOWUP_SECONDS=int(os.getenv("FOLLOWUP_SECONDS", "60")),
        PLATFORM=Platform, MAX_CONTENT_LENGTH=32 * 1024,
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
    )
    app.config.update(config or {})
    if app.config['FOLLOWUP_SECONDS'] <= 0:
        raise ValueError('FOLLOWUP_SECONDS phải lớn hơn 0.')
    with database(app) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY, prediction_id TEXT NOT NULL UNIQUE, version TEXT NOT NULL,
            prediction TEXT NOT NULL, probability REAL, threshold REAL, predicted_at TEXT NOT NULL,
            outcome INTEGER CHECK (outcome IN (0, 1)), outcome_at TEXT)""")

        columns = {row["name"] for row in db.execute("PRAGMA table_info(cases)")}
        for name, kind in (("threshold", "REAL"), ("discharge", "TEXT"), ("due", "TEXT"),
                           ("unreachable", "INTEGER"), ("sent", "INTEGER"),
                           ("expired", "INTEGER"), ("request_item", "TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE cases ADD COLUMN {name} {kind}")

        for row in db.execute("SELECT id, predicted_at, outcome_at FROM cases WHERE due IS NULL"):
            due = row["outcome_at"] or (datetime.fromisoformat(row["predicted_at"]).replace(tzinfo=timezone.utc)
                                        + timedelta(seconds=app.config["FOLLOWUP_SECONDS"])).isoformat()
            db.execute("UPDATE cases SET due = ? WHERE id = ?", (due, row["id"]))

        # Resume from the latest discharge, advancing at most 30 days while the demo was closed.
        start = datetime.fromisoformat(now())
        latest = db.execute("""SELECT predicted_at, discharge FROM cases
                               WHERE discharge IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
        base = start.astimezone().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        if latest:
            base = datetime.fromisoformat(latest["discharge"])
            stamp = datetime.fromisoformat(latest["predicted_at"]).replace(tzinfo=timezone.utc)
            start = max(stamp, start - timedelta(seconds=app.config["FOLLOWUP_SECONDS"]))
        app.config.update(CLOCK_START=start, CLOCK_DATE=base)

    @app.template_filter("percent_vi")
    def percent_vi(value):
        return f"{value * 100:.2f}".replace(".", ",") + "%"

    @app.template_filter("count_vi")
    def count_vi(value):
        return f"{value:,}".replace(",", ".") if isinstance(value, int) else "—"

    @app.before_request
    def protect_loopback_posts():
        if request.method == "POST" and (
            request.headers.get("Sec-Fetch-Site") == "cross-site"
            or request.headers.get("Origin") not in (None, request.host_url.rstrip("/"))
        ):
            return "Nguồn yêu cầu không hợp lệ.", 403

    def page(values=None, errors=None, message=None, status=200):
        clock = now()
        by_score = request.args.get("sort") == "score"
        with database(app) as db:
            cases = db.execute("""
                SELECT *, strftime('%d/%m/%Y', discharge) AS discharge_date,
                       strftime('%d/%m/%Y', discharge, '+30 days') AS deadline,
                       nullif(strftime('%H:%M', discharge), '00:00') AS due_time,
                       due <= ? AS mature, outcome IS NULL AND unreachable IS NULL AS pending
                FROM cases ORDER BY CASE WHEN ? THEN 0 WHEN NOT pending THEN 2
                                         WHEN mature THEN 0 ELSE 1 END, probability DESC, id DESC""",
                (clock, by_score),
            ).fetchall()
        return render_template(
            "index.html", numbers=NUMBERS, categories=CATEGORIES, diagnosis=DIAGNOSIS[0], option_label=option_label,
            clock=clock, today=simulated_time(app, clock), by_score=by_score,
            values=values or {}, errors=errors or {}, cases=cases, message=message,
        ), status

    @app.get("/")
    def index():
        return page(values=SAMPLE if request.args.get("sample") == "1" else None)

    @app.post("/predict")
    def predict():
        values = request.form.to_dict()
        try:
            features = transform(values)
            result = score_features(app, app.config["PLATFORM"](), features)
            with database(app) as db:
                case_id = db.execute("SELECT id FROM cases WHERE prediction_id = ?", (result["prediction_id"],)).fetchone()[0]
        except InvalidRecord as error:
            return page(values, error.errors, "Sửa các trường được đánh dấu.", 422)
        except PlatformError as error:
            return page(values, message=str(error), status=502)
        return redirect(url_for("index", _anchor=f"hs-{case_id}"), 303)

    @app.post("/cases/<int:case_id>/outcome")
    def outcome(case_id):
        label = request.form.get("label")
        if label not in {"0", "1", "unknown"}:
            return page(message="Chọn kết quả theo dõi.", status=422)
        with database(app) as db, db:
            row = db.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
            if not row:
                return page(message="Không tìm thấy hồ sơ.", status=404)
            if row["sent"]:
                return page(message="Nhãn đã gửi lên nền tảng nên không thể sửa.", status=409)
            if row["request_item"] or (row["outcome"] is not None and row["unreachable"] is None):
                return page(message="Không thể sửa nhãn đang đồng bộ hoặc nhãn của lô phát lại.", status=409)
            clock = now()
            if label == "0" and (not row["due"] or clock < row["due"]):
                return page(message="Chưa xác nhận đủ 30 ngày theo dõi nên chưa thể ghi nhãn âm.", status=422)
            unknown = label == "unknown"
            count = db.execute(
                """UPDATE cases SET outcome = ?, outcome_at = ?, unreachable = ?
                   WHERE id = ? AND sent IS NULL AND request_item IS NULL""",
                (None if unknown else int(label), max(clock, row["due"] or clock), unknown, case_id),
            ).rowcount
        if not count:
            return page(message="Ca không tồn tại hoặc kết quả đã được lưu.", status=409)
        return redirect(url_for("index", sort="score" if request.args.get("sort") == "score" else None, _anchor="cases"), 303)

    @app.get("/giam-sat")
    def monitor():
        replay = request.args.get("replay") == "1"
        error = None
        if replay:
            summary = Path(app.root_path) / "evidence/full-loop/summary.json"
            saved = json.loads(summary.read_bytes())
            decisions = saved.get("decisions", [])
            data = {"window": saved.get("window"), "run": saved.get("run"),
                    "champion": saved.get("after", {}).get("probe", {}).get("version"),
                    "decision": decisions[-1] if decisions else None,
                    "gate_checks": saved.get("gate_checks"), "captured": saved.get("after", {}).get("utc")}
        else:
            try:
                data = app.config["PLATFORM"]().status(details=True)
            except PlatformError as exc:
                data, error = {}, f"Không thể xem trực tiếp. {exc}"
        if data.get("captured"):
            data["captured"] = datetime.fromisoformat(data["captured"]).astimezone(timezone.utc).strftime("%d/%m/%Y %H:%M:%S UTC")
        run = data.get("run") or {}
        steps = {item["step"]: item["status"] for item in run.get("steps", [])}
        gate = run.get("gate") or {}
        verdict = gate.get("status")
        metric = gate.get("metric") or "chỉ số chính"
        metric = {"average_precision": "AP", "balanced_accuracy": "BA"}.get(metric, metric)
        decision = data.get("decision") or {}
        labels = decision.get("labels") or {}
        progress = data.get("progress", [])
        stages = {
            "Verify": "succeeded" if labels.get("verify") or "verify" in progress else None,
            "Xác nhận suy giảm": "succeeded" if decision.get("action") == "retrain" or "trigger" in progress else None,
            "Huấn luyện": steps.get("training"), "Đóng gói": steps.get("build"),
            "Staging": steps.get("staging"), "Gate": verdict or steps.get("gate"),
            "Chuyển phiên bản": steps.get("cutover") or ("succeeded" if run.get("state") == "applied"
                                                         else "skipped" if verdict == "fail" else None),
        }
        return render_template("monitor.html", replay=replay, data=data, stages=stages, metric=metric,
                               error=error, decision=decision, labels=labels)

    @app.get("/ct")
    def status():
        try:
            return jsonify(app.config["PLATFORM"]().status())
        except PlatformError as error:
            return jsonify(error=str(error)), 502

    @app.post("/ct/feedback")
    def feedback():
        try:
            return jsonify(submit_feedback(app, app.config["PLATFORM"](), now()))
        except PlatformError as error:
            return jsonify(error=str(error)), 502

    return app
