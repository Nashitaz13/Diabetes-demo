"""Standalone readmission follow-up demo. SQLite stores settings, IDs, model output and outcomes."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from flask import Flask, jsonify, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

from features import CATEGORIES, DIAGNOSIS, NUMBERS, SAMPLE, InvalidRecord, option_label, transform
from platform_api import Platform, PlatformError, validate_origin
from replay_runner import ReplayJobManager
from settings_store import (
    AppSettings,
    ensure_settings_table,
    load_dotenv_file,
    load_settings,
    parse_endpoint_url,
    public_view,
    save_settings,
)

FORM_MAX_BYTES = 32 * 1024
UPLOAD_MAX_BYTES = 50 * 1024 * 1024


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def database(app):
    db = sqlite3.connect(app.config["DATABASE"], timeout=10)
    db.row_factory = sqlite3.Row
    return closing(db)


def active_settings(app) -> AppSettings:
    return load_settings(app.config["DATABASE"], default_followup=app.config["FOLLOWUP_SECONDS"])


def active_followup_seconds(app) -> int:
    return active_settings(app).followup_seconds


def simulated_time(app, stamp):
    origin = app.config["CLOCK_START"]
    elapsed = datetime.fromisoformat(stamp) - origin
    return app.config["CLOCK_DATE"] + elapsed * (30 * 86400 / active_followup_seconds(app))


def _project_scope(app) -> str:
    return active_settings(app).project_id or ""


def submit_feedback(app, client, clock):
    """Keep manual outcomes bound to their original Inbox item. Replay uses bulk upload."""
    project_id = _project_scope(app)
    with database(app) as db:
        ready = {row["prediction_id"]: row for row in db.execute(
            """SELECT prediction_id, outcome, unreachable, request_item FROM cases
               WHERE COALESCE(project_id, '') = ?
                 AND outcome IS NOT NULL AND outcome_at <= ? AND sent IS NULL AND expired IS NULL""",
            (project_id, clock),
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
        if case["unreachable"] is None:  # Batch outcomes come from replay.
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
    due = outcome_at or (discharge + timedelta(seconds=active_followup_seconds(app))).isoformat()
    project_id = _project_scope(app)
    with database(app) as db, db:
        db.execute(
            """INSERT INTO cases (prediction_id, project_id, version, prediction, probability, threshold,
                                  predicted_at, outcome, outcome_at, discharge, due)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                result["prediction_id"],
                project_id,
                result["model_version_id"],
                prediction,
                probability,
                result.get("decision_threshold"),
                stamp,
                outcome,
                outcome_at,
                simulated_time(app, stamp).isoformat(timespec="seconds"),
                due,
            ),
        )
    return result


def _parse_trusted_hosts() -> list[str]:
    raw = os.getenv("DEMO_TRUSTED_HOSTS", "").strip()
    if not raw:
        return ["localhost", "127.0.0.1", "[::1]"]
    return [item.strip() for item in raw.split(",") if item.strip()]


def create_app(config=None):
    app = Flask(__name__)
    load_dotenv_file(Path(app.root_path) / ".env")
    default_db = Path(os.getenv("DEMO_DB") or Path(__file__).with_name("demo.sqlite3"))
    app.config.update(
        DATABASE=default_db,
        UPLOAD_DIR=default_db.parent / "uploads",
        FOLLOWUP_SECONDS=int(os.getenv("FOLLOWUP_SECONDS", "60")),
        PLATFORM=None,
        MAX_CONTENT_LENGTH=UPLOAD_MAX_BYTES,
        TRUSTED_HOSTS=_parse_trusted_hosts(),
        REPLAY_MANAGER=ReplayJobManager(),
    )
    app.config.update(config or {})
    if "UPLOAD_DIR" not in (config or {}):
        app.config["UPLOAD_DIR"] = Path(app.config["DATABASE"]).parent / "uploads"
    if app.config["FOLLOWUP_SECONDS"] <= 0:
        raise ValueError("FOLLOWUP_SECONDS phải lớn hơn 0.")

    platform_lock = threading.Lock()
    cached_client: dict[str, object] = {"signature": None, "instance": None}

    def get_platform() -> Platform:
        factory = app.config.get("PLATFORM")
        if factory is not None:
            return factory()
        settings = active_settings(app)
        with platform_lock:
            if cached_client["signature"] != settings or cached_client["instance"] is None:
                cached_client["instance"] = Platform(settings)
                cached_client["signature"] = settings
            return cached_client["instance"]  # type: ignore[return-value]

    def reset_platform_cache() -> None:
        with platform_lock:
            cached_client["signature"] = None
            cached_client["instance"] = None

    def settings_from_payload(payload: dict) -> AppSettings:
        saved = active_settings(app)
        clear_api_key = bool(payload.get("clear_api_key"))
        raw_api_key = str(payload.get("api_key") or "").strip()
        raw_endpoint = str(
            payload.get("endpoint_url") if "endpoint_url" in payload else saved.endpoint_url
        ).strip()
        try:
            gateway_url, project_id = parse_endpoint_url(raw_endpoint)
        except ValueError as exc:
            raise PlatformError(str(exc)) from None
        return saved.with_overrides(
            gateway_url=gateway_url or saved.gateway_url,
            project_id=project_id,
            api_key="" if clear_api_key else (raw_api_key or saved.api_key),
        )

    with database(app) as db, db:
        ensure_settings_table(db)
        db.execute("""CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY, prediction_id TEXT NOT NULL UNIQUE, version TEXT NOT NULL,
            prediction TEXT NOT NULL, probability REAL, threshold REAL, predicted_at TEXT NOT NULL,
            outcome INTEGER CHECK (outcome IN (0, 1)), outcome_at TEXT)""")

        columns = {row["name"] for row in db.execute("PRAGMA table_info(cases)")}
        for name, kind in (
            ("project_id", "TEXT DEFAULT ''"),
            ("threshold", "REAL"),
            ("discharge", "TEXT"),
            ("due", "TEXT"),
            ("unreachable", "INTEGER"),
            ("sent", "INTEGER"),
            ("expired", "INTEGER"),
            ("request_item", "TEXT"),
        ):
            if name not in columns:
                db.execute(f"ALTER TABLE cases ADD COLUMN {name} {kind}")

        initial_followup = active_followup_seconds(app)
        for row in db.execute("SELECT id, predicted_at, outcome_at FROM cases WHERE due IS NULL"):
            due = row["outcome_at"] or (datetime.fromisoformat(row["predicted_at"]).replace(tzinfo=timezone.utc)
                                        + timedelta(seconds=initial_followup)).isoformat()
            db.execute("UPDATE cases SET due = ? WHERE id = ?", (due, row["id"]))

        # Resume from the latest discharge, advancing at most 30 days while the demo was closed.
        start = datetime.fromisoformat(now())
        latest = db.execute("""SELECT predicted_at, discharge FROM cases
                               WHERE discharge IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
        base = start.astimezone().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        if latest:
            base = datetime.fromisoformat(latest["discharge"])
            stamp = datetime.fromisoformat(latest["predicted_at"]).replace(tzinfo=timezone.utc)
            start = max(stamp, start - timedelta(seconds=initial_followup))
        app.config.update(CLOCK_START=start, CLOCK_DATE=base)

    @app.context_processor
    def inject_nav_context():
        settings = active_settings(app)
        label = f"Model {settings.project_id[:8]}" if settings.project_id else ""
        return {
            "nav_connection": {
                "is_configured": settings.is_configured or app.config.get("PLATFORM") is not None,
                "project_label": label,
                "project_id": settings.project_id,
            },
            "active_endpoint": request.endpoint,
        }

    @app.template_filter("percent_vi")
    def percent_vi(value):
        return f"{value * 100:.2f}".replace(".", ",") + "%"

    @app.template_filter("count_vi")
    def count_vi(value):
        return f"{value:,}".replace(",", ".") if isinstance(value, int) else "-"

    @app.before_request
    def protect_loopback_posts():
        if request.method == "POST":
            if (
                request.headers.get("Sec-Fetch-Site") == "cross-site"
                or request.headers.get("Origin") not in (None, request.host_url.rstrip("/"))
            ):
                return "Nguồn yêu cầu không hợp lệ.", 403
            if request.path != "/api/replay/start" and (request.content_length or 0) > FORM_MAX_BYTES:
                return "Dữ liệu gửi lên vượt quá giới hạn cho phép.", 413

    def page(values=None, errors=None, message=None, status=200):
        clock = now()
        by_score = request.args.get("sort") == "score"
        page_size = 20
        try:
            current_page = int(request.args.get("page", "1"))
        except ValueError:
            current_page = 1
        current_page = max(1, current_page)
        project_id = _project_scope(app)
        followup_seconds = active_followup_seconds(app)
        with database(app) as db:
            totals = db.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN outcome IS NULL AND unreachable IS NULL THEN 1 ELSE 0 END) AS pending
                   FROM cases
                   WHERE COALESCE(project_id, '') = ?""",
                (project_id,),
            ).fetchone()
            total_cases = int(totals["total"] or 0)
            pending_count = int(totals["pending"] or 0)
            total_pages = max(1, math.ceil(total_cases / page_size))
            current_page = min(current_page, total_pages)
            offset = (current_page - 1) * page_size
            cases = db.execute("""
                SELECT *, strftime('%d/%m/%Y', discharge) AS discharge_date,
                       strftime('%d/%m/%Y', discharge, '+30 days') AS deadline,
                       nullif(strftime('%H:%M', discharge), '00:00') AS due_time,
                       due <= ? AS mature, outcome IS NULL AND unreachable IS NULL AS pending
                FROM cases
                WHERE COALESCE(project_id, '') = ?
                ORDER BY CASE WHEN ? THEN 0 WHEN NOT pending THEN 2
                              WHEN mature THEN 0 ELSE 1 END, probability DESC, id DESC
                LIMIT ? OFFSET ?""",
                (clock, project_id, by_score, page_size, offset),
            ).fetchall()
        return render_template(
            "index.html",
            numbers=NUMBERS,
            categories=CATEGORIES,
            diagnosis=DIAGNOSIS[0],
            option_label=option_label,
            clock=clock,
            today=simulated_time(app, clock),
            followup_seconds=followup_seconds,
            by_score=by_score,
            values=values or {},
            errors=errors or {},
            cases=cases,
            pending_count=pending_count,
            total_cases=total_cases,
            current_page=current_page,
            total_pages=total_pages,
            page_size=page_size,
            message=message,
        ), status

    @app.get("/")
    def index():
        return page(values=SAMPLE if request.args.get("sample") == "1" else None)

    @app.post("/predict")
    def predict():
        values = request.form.to_dict()
        try:
            features = transform(values)
            result = score_features(app, get_platform(), features)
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
        project_id = _project_scope(app)
        with database(app) as db, db:
            row = db.execute(
                "SELECT * FROM cases WHERE id = ? AND COALESCE(project_id, '') = ?",
                (case_id, project_id),
            ).fetchone()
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
                   WHERE id = ? AND COALESCE(project_id, '') = ? AND sent IS NULL AND request_item IS NULL""",
                (None if unknown else int(label), max(clock, row["due"] or clock), unknown, case_id, project_id),
            ).rowcount
        if not count:
            return page(message="Ca không tồn tại hoặc kết quả đã được lưu.", status=409)
        return redirect(url_for("index", sort="score" if request.args.get("sort") == "score" else None, _anchor="cases"), 303)

    @app.get("/monitor")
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
                data = get_platform().status(details=True)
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

    @app.get("/settings")
    def settings_page():
        saved = request.args.get("saved") == "1"
        return render_template(
            "settings.html",
            settings=public_view(active_settings(app)),
            errors={},
            message="Đã lưu cấu hình thành công." if saved else None,
            notice_kind="success" if saved else None,
        )

    @app.post("/settings")
    def save_settings_page():
        form = request.form
        errors: dict[str, str] = {}
        endpoint_raw = (form.get("endpoint_url") or "").strip()
        api_key = (form.get("api_key") or "").strip()
        clear_api_key = form.get("clear_api_key") == "1"
        followup_raw = (form.get("followup_seconds") or "").strip()

        gateway_url = ""
        project_id = ""
        try:
            gateway_url, project_id = parse_endpoint_url(endpoint_raw)
        except ValueError as exc:
            errors["endpoint_url"] = str(exc)

        followup_seconds = 60
        try:
            followup_seconds = int(followup_raw)
            if not 1 <= followup_seconds <= 86400:
                raise ValueError
        except ValueError:
            errors["followup_seconds"] = "Nhập số nguyên từ 1 đến 86400 giây."

        if errors:
            view = public_view(active_settings(app))
            view.update({
                "endpoint_url": endpoint_raw,
                "followup_seconds": followup_raw,
            })
            return render_template(
                "settings.html",
                settings=view,
                errors=errors,
                message="Vui lòng kiểm tra lại các trường cấu hình bị lỗi.",
                notice_kind="error",
            ), 422

        updates: dict[str, object] = {
            "endpoint_url": endpoint_raw,
            "project_id": project_id,
            "api_key": api_key,
            "followup_seconds": followup_seconds,
        }
        if gateway_url:
            updates["gateway_url"] = gateway_url

        save_settings(
            app.config["DATABASE"],
            updates,
            clear_api_key=clear_api_key,
        )
        reset_platform_cache()
        return redirect(url_for("settings_page", saved="1"), 303)

    @app.post("/api/settings/test")
    def api_test_connection():
        payload = request.get_json(silent=True) or {}
        try:
            temp_settings = settings_from_payload(payload)
            factory = app.config.get("PLATFORM")
            client = factory() if factory is not None else Platform(temp_settings)
            result = client.test_connection()
            return jsonify(result)
        except PlatformError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 422

    @app.get("/replay")
    def replay_page():
        settings = active_settings(app)
        return render_template(
            "replay.html",
            settings=public_view(settings),
            job=app.config["REPLAY_MANAGER"].snapshot(),
        )

    @app.post("/api/replay/start")
    def api_replay_start():
        settings = active_settings(app)
        form = request.form
        uploaded = request.files.get("csv_file")
        csv_path: Path | None = None
        csv_name = ""

        if uploaded and uploaded.filename:
            safe_name = secure_filename(uploaded.filename)
            if not safe_name.lower().endswith(".csv"):
                return jsonify({"error": "Chỉ chấp nhận tệp dữ liệu định dạng .csv."}), 422
            upload_dir = Path(app.config["UPLOAD_DIR"])
            upload_dir.mkdir(parents=True, exist_ok=True)
            dest = upload_dir / f"{uuid4().hex[:8]}_{safe_name}"
            uploaded.save(dest)
            csv_path = dest
            csv_name = uploaded.filename
            save_settings(app.config["DATABASE"], {"last_csv_path": str(dest), "last_csv_name": csv_name})
        elif settings.last_csv_path and Path(settings.last_csv_path).is_file():
            csv_path = Path(settings.last_csv_path)
            csv_name = settings.last_csv_name or csv_path.name
        else:
            return jsonify({"error": "Vui lòng chọn tệp CSV UCI (diabetic_data.csv) để phát lại."}), 422

        try:
            count = int(form.get("count", "500"))
            delay = float(form.get("delay", "60"))
            workers = int(form.get("workers", "4"))
            seed = int(form.get("seed", "445"))
            align = int(form.get("align", "0"))
            align_offset = int(form.get("align_offset", "0"))
        except ValueError:
            return jsonify({"error": "Tham số số lượng, độ trễ, luồng hoặc căn lề không hợp lệ."}), 422

        if (
            not 1 <= count <= 20000
            or not math.isfinite(delay)
            or not 0 <= delay <= 86400
            or not 1 <= workers <= 8
            or not 0 <= align <= 86400
            or not 0 <= align_offset < max(1, align)
        ):
            return jsonify({"error": "Giá trị tham số nằm ngoài phạm vi hợp lệ (count 1–20000, workers 1–8, delay/align 0–86400)."}), 422

        drill = form.get("drill") in {"1", "true", "on"}
        auto_feedback = form.get("auto_feedback") in {"1", "true", "on"}

        try:
            client = get_platform()
            if hasattr(client, "_require_project"):
                client._require_project()
            snapshot = app.config["REPLAY_MANAGER"].start(
                csv_path=csv_path,
                csv_name=csv_name,
                count=count,
                delay=delay,
                workers=workers,
                seed=seed,
                align=align,
                align_offset=align_offset,
                drill=drill,
                auto_feedback=auto_feedback,
                client=client,
                score_fn=lambda c, features, label, arrives: score_features(app, c, features, label, arrives),
                feedback_fn=lambda c: submit_feedback(app, c, now()),
            )
            return jsonify(snapshot), 202
        except PlatformError as exc:
            return jsonify({"error": str(exc)}), 409 if "Đang có một lô" in str(exc) else 422

    @app.get("/api/replay/status")
    def api_replay_status():
        return jsonify(app.config["REPLAY_MANAGER"].snapshot())

    @app.post("/api/replay/stop")
    def api_replay_stop():
        stopped = app.config["REPLAY_MANAGER"].stop()
        return jsonify({"stopping": stopped, **app.config["REPLAY_MANAGER"].snapshot()})

    @app.post("/api/demo/reset")
    def api_demo_reset():
        payload = request.get_json(silent=True) or {}
        clear_csv = bool(payload.get("clear_csv"))
        try:
            job_snapshot = app.config["REPLAY_MANAGER"].reset()
        except PlatformError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409

        project_id = _project_scope(app)
        with database(app) as db, db:
            cursor = db.execute("DELETE FROM cases WHERE COALESCE(project_id, '') = ?", (project_id,))
            deleted = int(cursor.rowcount if cursor.rowcount is not None else 0)

        if clear_csv:
            current = active_settings(app)
            saved_path = Path(current.last_csv_path) if current.last_csv_path else None
            upload_root = Path(app.config["UPLOAD_DIR"]).resolve()
            if saved_path is not None:
                try:
                    resolved = saved_path.resolve()
                    if resolved.is_relative_to(upload_root) and resolved.is_file():
                        resolved.unlink(missing_ok=True)
                except OSError:
                    pass
            save_settings(app.config["DATABASE"], {"last_csv_path": "", "last_csv_name": ""})

        extra = " và đã xóa tệp CSV lưu sẵn" if clear_csv else ""
        return jsonify({
            "ok": True,
            "deleted_cases": deleted,
            "cleared_csv": clear_csv,
            "job": job_snapshot,
            "message": f"Đã xóa {deleted} hồ sơ{extra} và đặt lại trạng thái demo.",
        })

    @app.get("/ct")
    def status():
        try:
            return jsonify(get_platform().status())
        except PlatformError as error:
            return jsonify(error=str(error)), 502

    @app.post("/ct/feedback")
    def feedback():
        try:
            return jsonify(submit_feedback(app, get_platform(), now()))
        except PlatformError as error:
            return jsonify(error=str(error)), 502

    return app
