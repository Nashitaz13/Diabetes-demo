from datetime import datetime, timedelta, timezone
import io
import sqlite3
import time

import pandas as pd
import pytest

from app import create_app, database, now, score_features, submit_feedback
from features import SAMPLE, InvalidRecord, transform
from preprocessing import FEATURE_ORDER, preprocess_uci_diabetes_data


def test_standalone_preprocessing_produces_twenty_features():
    raw = SAMPLE | {key: int(value) for key, value in SAMPLE.items() if value.isdecimal()}
    raw.update(readmitted="<30", patient_nbr=42)
    reference = preprocess_uci_diabetes_data(pd.DataFrame([raw]))
    assert len(FEATURE_ORDER) == 20
    features = transform(SAMPLE)
    assert features == reference[FEATURE_ORDER].iloc[0].to_dict()
    assert features["primary_diagnosis"] == "Diabetes"
    assert features["age"] == "Over 60 years"
    assert features["admission_source_id"] == "Emergency"
    assert features["medicare"] == 1 and features["medicaid"] == 0
    assert features["had_inpatient_days"] == 0


@pytest.mark.parametrize(("field", "value"), [
    ("gender", ""), ("age", "[100-110)"), ("time_in_hospital", "1.5"),
    ("time_in_hospital", "0"), ("time_in_hospital", "15"), ("medical_specialty", "UnknownExtra"),
    ("diag_1", "bad value"),
])
def test_invalid_record_never_calls_platform(tmp_path, field, value):
    def never():
        pytest.fail("Invalid form reached the platform client")

    app = create_app({"DATABASE": tmp_path / "test.sqlite3", "PLATFORM": never})
    with pytest.raises(InvalidRecord) as caught:
        transform(SAMPLE | {field: value})
    assert field in caught.value.errors
    result = app.test_client().post("/predict", data=SAMPLE | {field: value})
    assert result.status_code == 422
    assert f'id="{field}-error"'.encode() in result.data


def test_manual_route_keeps_positive_when_negative_is_early(tmp_path):
    client = FakePlatform()
    app = create_app({"DATABASE": tmp_path / "case.sqlite3", "PLATFORM": lambda: client})
    web = app.test_client()
    result = web.post("/predict", data=SAMPLE, follow_redirects=True)
    assert result.status_code == 200
    assert "11,19%".encode() in result.data
    assert "10,99%".encode() in result.data
    assert "Đạt ngưỡng 10,99%".encode() in result.data
    assert web.post("/cases/1/outcome", data={"label": "1"}).status_code == 303
    assert web.post("/cases/1/outcome", data={"label": "0"}).status_code == 422
    with database(app) as db:
        case = db.execute("SELECT * FROM cases").fetchone()
    assert case["version"] == "version"
    assert case["outcome"] == 1


class FakePlatform:
    def __init__(self):
        self.received = set()

    def predict(self, features):
        assert len(features) == 20
        return {"prediction_id": "reserved", "model_version_id": "version",
                "prediction": "Readmission within 30 Days", "positive_class_probability": 0.1119, "decision_threshold": 0.1099}

    def ct(self, endpoint, params):
        assert endpoint == "labeling-inbox"
        deadline = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        rows = [] if "reserved" in self.received else [{"prediction_id": "reserved", "expires_at": deadline, "item_id": "item", "request_id": "req"}]
        return {"results": rows, "count": len(rows), "page_size": 100}

    def send_item(self, item, label):
        assert item["request_id"] == "req" and item["item_id"] == "item" and label == "1"
        self.received.add(item["prediction_id"])
        return {"status": "revealed", "item_id": item["item_id"]}

    def upload(self, rows):
        assert rows == [{"prediction_id": "reserved", "label": "1"}]
        assert "reserved" not in self.received
        self.received.add("reserved")
        return {"accepted": 1, "duplicate": 0, "late": 0, "invalid": 0, "not_found": 0}


def test_delayed_feedback_sent_once_when_reserved(tmp_path):
    app = create_app({"DATABASE": tmp_path / "feedback.sqlite3"})
    client = FakePlatform()
    arrives = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(timespec="seconds")
    score_features(app, client, transform(SAMPLE), 1, arrives)
    assert submit_feedback(app, client, now())["accepted"] == 0
    assert submit_feedback(app, client, arrives)["accepted"] == 1
    assert submit_feedback(app, client, arrives)["accepted"] == 0


def test_cross_origin_post_is_blocked(tmp_path):
    app = create_app({"DATABASE": tmp_path / "origin.sqlite3"})
    web = app.test_client()
    assert web.post("/predict", data=SAMPLE, headers={"Origin": "https://example.org"}).status_code == 403
    assert web.get("/", headers={"Host": "example.org"}).status_code == 400

def test_status_counts_each_requested_item_once(monkeypatch):
    from platform_api import Platform

    monkeypatch.setenv("MLOPS_PROJECT_ID", "00000000-0000-4000-8000-000000000001")
    platform = Platform()
    monkeypatch.setattr(platform, "owner_headers", dict)
    monkeypatch.setattr(platform, "request", lambda *args, **kwargs: {"active_endpoint": {"version_id": "version"}})
    responses = {
        "overview": {"configured": True, "episode_key": "episode", "mode": "live"},
        "evidence-windows": {"results": []},
        "labeling-inbox": {"count": 2, "counts": {"pending": 0, "revealed": 1, "expired": 2}},
    }
    monkeypatch.setattr(platform, "ct", lambda path, params=None: responses[path])
    status = platform.status()
    assert status["requested"] == 2
    assert status["received"] == 1

def test_drill_changes_only_outcome_in_defined_group():
    from replay import simulated_outcome

    at_boundary = {"had_inpatient_days": 0, "num_medications": 16}
    assert simulated_outcome(at_boundary, 0) == 1
    assert simulated_outcome(at_boundary | {"num_medications": 15}, 0) == 0
    assert simulated_outcome(at_boundary | {"had_inpatient_days": 1}, 0) == 0
    assert at_boundary == {"had_inpatient_days": 0, "num_medications": 16}


def test_progress_uses_completed_steps_when_gate_rejects(monkeypatch, tmp_path):
    from platform_api import Platform

    monkeypatch.setenv("MLOPS_PROJECT_ID", "00000000-0000-4000-8000-000000000001")
    platform = Platform()
    monkeypatch.setattr(platform, "owner_headers", dict)
    monkeypatch.setattr(platform, "request", lambda *args, **kwargs: {"active_endpoint": {"version_id": "old"}})
    rows = {
        "overview": {"configured": True, "mode": "live", "episode_key": "e", "latest_run": {"id": "r"}},
        "evidence-windows": {"results": []},
        "labeling-inbox": {"count": 400, "counts": {"revealed": 400}},
        "maintenance-runs/r": {"state": "failed", "gate": {"status": "fail"},
                               "steps": [{"step": "training", "status": "succeeded"}]},
    }
    monkeypatch.setattr(platform, "ct", lambda path, params=None: rows[path])
    assert platform.status()["progress"] == ["verify", "trigger", "train", "gate"]
    app = create_app({"DATABASE": tmp_path / "live.db", "PLATFORM": lambda: platform})
    html = app.test_client().get("/monitor").text
    assert "Huấn luyện</dt><dd>Hoàn thành" in html
    assert "Gate</dt><dd>Từ chối" in html
    assert "Thất bại" not in html and "old" in html
    rows["maintenance-runs/r"]["gate"].update(metric="balanced_accuracy", checks=[
        {"id": "C1", "value": 0.002, "comparison": ">=", "limit": 0.01, "pass": False},
    ])
    html = app.test_client().get("/monitor").text
    assert "Mức tăng BA trên nhãn mới" in html and "Mức tăng AP" not in html


def test_existing_sqlite_cases_still_render(tmp_path):
    import sqlite3

    db_file = tmp_path / "old.sqlite3"
    with sqlite3.connect(db_file) as db:
        db.execute("""CREATE TABLE cases (
            id INTEGER PRIMARY KEY, prediction_id TEXT, version TEXT, prediction TEXT,
            probability REAL, predicted_at TEXT, outcome INTEGER, outcome_at TEXT)""")
        db.execute("INSERT INTO cases VALUES (1, 'existing', 'old', '1', 0.1, '2026-12-26', NULL, NULL)")
    app = create_app({"DATABASE": db_file})
    html = app.test_client().get("/").text
    assert "existing" in html and 'data-title="Xuất viện">-' in html
    with database(app) as db, db:
        db.execute("UPDATE cases SET discharge = '2026-12-26'")
    html = app.test_client().get("/").text
    assert "26/12/2026" in html and "25/01/2027" in html
    with database(app) as db:
        assert db.execute("SELECT discharge FROM cases").fetchone()[0] == "2026-12-26"


@pytest.fixture
def manual(tmp_path):
    platform = FakePlatform()
    app = create_app({"DATABASE": tmp_path / "manual.db", "PLATFORM": lambda: platform})
    web = app.test_client()
    assert web.post("/predict", data=SAMPLE).status_code == 303
    return web, platform


def test_negative_requires_deadline(manual, monkeypatch):
    web, _ = manual
    assert web.post("/cases/1/outcome", data={"label": "0"}).status_code == 422
    monkeypatch.setattr("app.now", lambda: "2099-01-01T00:00:00+00:00")
    assert web.post("/cases/1/outcome", data={"label": "0"}).status_code == 303


def test_positive_waits_for_deadline(manual):
    web, platform = manual
    assert web.post("/cases/1/outcome", data={"label": "1"}).status_code == 303
    assert web.post("/ct/feedback").json["accepted"] == 0
    assert submit_feedback(web.application, platform, "2099")["accepted"] == 1
    assert "Đã gửi" in web.get("/").text


def test_unreachable_never_uploaded(manual):
    web, platform = manual
    assert web.post("/cases/1/outcome", data={"label": "unknown"}).status_code == 303
    assert submit_feedback(web.application, platform, "2099")["accepted"] == 0


def test_evidence_separates_gate_from_training(tmp_path):
    app = create_app({"DATABASE": tmp_path / "offline.db", "PLATFORM": lambda: pytest.fail()})
    html = app.test_client().get("/monitor?replay=1").text
    assert "Phát lại bằng chứng lượt chạy 26/12/2026" in html
    assert "Huấn luyện</dt><dd>Hoàn thành" in html
    assert "Gate</dt><dd>Từ chối" in html
    assert "C1 · Mức tăng AP trên nhãn mới" in html and "0,0078</strong> (cần ≥ 0,01)" in html
    assert "C2 · Mức giảm AP trên tập lịch sử" in html
    assert "C3 · Mức giảm recall trên tập lịch sử" in html
    assert "C4 · Mức tăng Brier trên tập lịch sử" in html and "-0,000005" in html
    assert "3.000" in html and "/ct/feedback" not in html


def test_mixed_upload_marks_only_confirmed_rows(tmp_path, monkeypatch):
    app = create_app({"DATABASE": tmp_path / "mixed.db"})
    platform = FakePlatform()
    with database(app) as db, db:
        db.executemany("""INSERT INTO cases(prediction_id, version, prediction, predicted_at, outcome, outcome_at)
                          VALUES (?, 'version', '1', '2026-01-01', 1, '2026-01-02')""", [('first',), ('late',)])
    inbox = [{"prediction_id": key, "expires_at": "2099-01-01T00:00:00Z"} for key in ("first", "late")]
    monkeypatch.setattr(platform, "ct", lambda *args: {"results": inbox, "page_size": 100, "count": 2})
    monkeypatch.setattr(platform, "upload", lambda rows: {
        "accepted": 1, "duplicate": 0, "late": 1, "invalid": 0, "not_found": 0,
        "errors": [{"code": "late", "prediction_id": "late"}],
    })
    submit_feedback(app, platform, "2026-01-03")
    with database(app) as db:
        assert dict(db.execute("SELECT prediction_id, sent FROM cases")) == {"first": 1, "late": None}
        assert db.execute("SELECT expired FROM cases WHERE prediction_id = 'late'").fetchone()[0]


def test_queue_prioritizes_due_then_pending_then_finished(tmp_path):
    app = create_app({"DATABASE": tmp_path / "queue.db"})
    with database(app) as db, db:
        db.executemany("""INSERT INTO cases(prediction_id, version, prediction, predicted_at, due, probability, outcome)
                          VALUES (?, 'v', '1', '2026-01-01', ?, ?, ?)""", [
            ('a', '2099-01-01', .7, None), ('b', '2000-01-01', .2, None),
            ('c', '2000-01-01', .9, 1), ('d', '2000-01-01', .4, None),
        ])
    web = app.test_client()
    for path, order in [('/', [4, 2, 1, 3]), ('/?sort=score', [3, 1, 4, 2])]:
        html = web.get(path).text
        assert sorted(order, key=lambda i: html.index(f'HS-{i:04d}')) == order


def test_simulated_calendar_matches_exact_deadline(tmp_path, monkeypatch):
    start = datetime(2026, 11, 26, 8, tzinfo=timezone.utc)
    monkeypatch.setattr("app.now", lambda: start.isoformat())
    app = create_app({"DATABASE": tmp_path / "clock.db", "PLATFORM": FakePlatform})
    web = app.test_client()
    web.post("/predict", data=SAMPLE)
    for seconds, date in [(59, "25/12/2026"), (60, "26/12/2026")]:
        monkeypatch.setattr("app.now", lambda: (start + timedelta(seconds=seconds)).isoformat())
        html = web.get("/").text
        assert "Hôm nay (mô phỏng)" in html and date in html
        assert "26/11/2026" in html and "26/12/2026" in html
        assert web.post("/cases/1/outcome", data={"label": "0"}).status_code == (422 if seconds == 59 else 303)


def test_expired_request_cannot_move_to_another_window(manual, monkeypatch):
    web, platform = manual
    web.post("/cases/1/outcome", data={"label": "1"})
    old = {"prediction_id": "reserved", "status": "expired", "request_id": "old", "window_id": "w1",
           "expires_at": "2000-01-01T00:00:00Z"}
    new = dict(old, status="reserved", request_id="new", window_id="w2", expires_at="2099-01-01T00:00:00Z")
    items = [new, old]
    monkeypatch.setattr(platform, "ct", lambda *args: {"results": items, "page_size": 100, "count": len(items)})
    for batch in ([new, old], [new]):
        items[:] = batch
        assert submit_feedback(web.application, platform, "2099")["accepted"] == 0
        assert "Yêu cầu đã hết hạn" in web.get("/").text
    with database(web.application) as db:
        assert db.execute("SELECT outcome FROM cases").fetchone()[0] == 1


def test_unsent_corrections_and_sent_lock(manual):
    web, platform = manual
    for label in ("1", "unknown", "1"):
        assert web.post("/cases/1/outcome", data={"label": label}).status_code == 303
        assert "Sửa kết quả" in web.get("/").text
    assert submit_feedback(web.application, platform, "2099")["accepted"] == 1
    result = web.post("/cases/1/outcome", data={"label": "unknown"})
    assert result.status_code == 409 and "đã gửi" in result.text
    assert "Sửa kết quả" not in web.get("/").text


def test_outcome_error_stylesheet_and_translations(manual):
    web, _ = manual
    result = web.post("/cases/1/outcome", data={"label": ""})
    assert result.status_code == 422 and 'href="/static/style.css"' in result.text
    assert web.get("/static/style.css").mimetype == "text/css"
    html = web.get("/?sample=1").text
    assert 'value="[60-70)">60–69 tuổi' in html
    assert 'value="4">Chuyển từ bệnh viện' in html
    assert 'value="Down">Giảm liều' in html
    assert 'value="InternalMedicine">Nội tổng quát' in html
    assert "chọn được từ" in html


def test_replay_time_and_live_failure(tmp_path):
    from platform_api import PlatformError

    def offline():
        raise PlatformError("Không kết nối được với API nền tảng cục bộ.")

    web = create_app({"DATABASE": tmp_path / "offline.db", "PLATFORM": offline}).test_client()
    html = web.get("/monitor?replay=1").text
    assert "Phiên bản phục vụ lúc nghiệm thu" in html and "Phiên bản đang phục vụ" not in html
    assert "34c7e329" in html and "26/12/2026 10:22:20 UTC" in html
    assert "Không thể xem trực tiếp" in web.get("/monitor").text


def test_expired_reserved_item_stays_local(manual, monkeypatch):
    web, platform = manual
    web.post("/cases/1/outcome", data={"label": "1"})
    item = {"prediction_id": "reserved", "status": "reserved", "item_id": "old",
            "request_id": "ended", "expires_at": "2000-01-01T00:00:00Z"}
    monkeypatch.setattr(platform, "ct", lambda *args: {"results": [item], "page_size": 100, "count": 1})
    assert submit_feedback(web.application, platform, "2099")["accepted"] == 0
    assert "Yêu cầu đã hết hạn" in web.get("/").text
    assert web.post("/cases/1/outcome", data={"label": "unknown"}).status_code == 303
    assert not platform.received


def test_owner_feedback_uses_specific_request_and_item(monkeypatch):
    from platform_api import Platform

    monkeypatch.setenv("MLOPS_PROJECT_ID", "00000000-0000-4000-8000-000000000001")
    platform = Platform()
    monkeypatch.setattr(platform, "owner_headers", dict)
    monkeypatch.setattr(platform, "request", lambda method, origin, path, **kw: (method, path, kw))
    method, path, body = platform.send_item({"request_id": "target", "item_id": "item"}, "0")
    assert method == "POST" and path.endswith("/label-requests/target/feedback/")
    assert body["payload"] == {"item_id": "item", "label": "0"}
    assert body["headers"]["Idempotency-Key"] == "item"


def test_secret_box_encrypts_decrypts_and_rejects_tampering(tmp_path):
    from secret_box import PREFIX, decrypt_secret, encrypt_secret, load_or_create_key

    key = load_or_create_key(tmp_path / "demo.sqlite3")
    token = encrypt_secret(key, "SuperSecret#2026!")
    assert token.startswith(PREFIX)
    assert "SuperSecret" not in token
    assert decrypt_secret(key, token) == "SuperSecret#2026!"
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    assert decrypt_secret(key, tampered) == ""


def test_validate_origin_allows_local_and_https_production():
    from platform_api import PlatformError, validate_origin

    assert validate_origin("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"
    assert validate_origin("https://api.mllife.example.com") == "https://api.mllife.example.com"
    for bad in ("ftp://example.com", "http://user:pass@localhost:8000", "https://api.example.com/v1", "not-a-url"):
        with pytest.raises(PlatformError):
            validate_origin(bad)


def test_parse_endpoint_url_valid_and_invalid():
    from settings_store import parse_endpoint_url

    pid = "11111111-1111-4111-8111-111111111111"
    origin, parsed_id = parse_endpoint_url(f"https://gw.example.com/projects/{pid}/champion/predict/")
    assert origin == "https://gw.example.com"
    assert parsed_id == pid
    origin2, parsed_id2 = parse_endpoint_url(f"http://127.0.0.1:5001/projects/{pid}/champion/predict")
    assert origin2 == "http://127.0.0.1:5001"
    assert parsed_id2 == pid
    for bad in (
        "ftp://gw.example.com/projects/" + pid + "/champion/predict",
        "https://gw.example.com/wrong/path",
        "https://gw.example.com/projects/not-a-uuid/champion/predict",
        "https://user:pass@gw.example.com/projects/" + pid + "/champion/predict",
        "https://gw.example.com/projects/" + pid + "/champion/predict?x=1",
    ):
        with pytest.raises(ValueError):
            parse_endpoint_url(bad)


def test_dotenv_loader_populates_missing_vars_without_overriding(tmp_path, monkeypatch):
    from settings_store import load_dotenv_file

    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\nDEMO_TEST_KEY_A=from_file\nDEMO_TEST_KEY_B='quoted_val'\nDEMO_TEST_KEY_C=from_file\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DEMO_TEST_KEY_A", raising=False)
    monkeypatch.delenv("DEMO_TEST_KEY_B", raising=False)
    monkeypatch.setenv("DEMO_TEST_KEY_C", "from_shell")
    load_dotenv_file(env_file)
    import os

    assert os.environ["DEMO_TEST_KEY_A"] == "from_file"
    assert os.environ["DEMO_TEST_KEY_B"] == "quoted_val"
    assert os.environ["DEMO_TEST_KEY_C"] == "from_shell"


def test_settings_web_form_stores_endpoint_and_encrypts_api_key_only(tmp_path, monkeypatch):
    from secret_box import PREFIX
    from settings_store import load_settings

    monkeypatch.setenv("MLOPS_CONTROL_URL", "https://internal-cp.example.com")
    monkeypatch.setenv("MLOPS_OWNER_EMAIL", "hidden-owner@example.com")
    monkeypatch.setenv("MLOPS_OWNER_PASSWORD", "HiddenOwnerPass!")

    db_path = tmp_path / "settings.sqlite3"
    app = create_app({"DATABASE": db_path})
    web = app.test_client()
    project_id = "11111111-1111-4111-8111-111111111111"
    endpoint = f"https://gateway.example.com/projects/{project_id}/champion/predict"

    resp = web.post("/settings", data={
        "endpoint_url": endpoint,
        "api_key": "sk-secret-key-999",
        "followup_seconds": "90",
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "Đã lưu cấu hình" in resp.text
    # Secrets and backend infrastructure URLs/credentials must never be rendered in HTML.
    assert "sk-secret-key-999" not in resp.text
    assert "internal-cp.example.com" not in resp.text
    assert "hidden-owner@example.com" not in resp.text
    assert "HiddenOwnerPass!" not in resp.text

    with sqlite3.connect(db_path) as db:
        raw_map = dict(db.execute("SELECT key, value FROM app_settings"))
    assert raw_map["api_key"].startswith(PREFIX)
    assert "sk-secret-key-999" not in raw_map["api_key"]
    assert "owner_password" not in raw_map
    assert "control_url" not in raw_map

    loaded = load_settings(db_path)
    assert loaded.endpoint_url == endpoint
    assert loaded.gateway_url == "https://gateway.example.com"
    assert loaded.project_id == project_id
    assert loaded.api_key == "sk-secret-key-999"
    assert loaded.control_url == "https://internal-cp.example.com"
    assert loaded.owner_email == "hidden-owner@example.com"
    assert loaded.owner_password == "HiddenOwnerPass!"
    assert loaded.followup_seconds == 90

    # Re-saving with blank API key preserves it; clear_api_key wipes it.
    assert web.post("/settings", data={"endpoint_url": endpoint, "api_key": "", "followup_seconds": "60"}).status_code == 303
    assert load_settings(db_path).api_key == "sk-secret-key-999"
    assert web.post("/settings", data={"endpoint_url": endpoint, "api_key": "", "clear_api_key": "1", "followup_seconds": "60"}).status_code == 303
    assert load_settings(db_path).api_key == ""


def test_cases_are_isolated_by_selected_project(tmp_path):
    class CounterPlatform(FakePlatform):
        def __init__(self):
            super().__init__()
            self.n = 0

        def predict(self, features):
            self.n += 1
            return {
                "prediction_id": f"pred-{self.n}",
                "model_version_id": "v1",
                "prediction": "Readmission within 30 Days",
                "positive_class_probability": 0.25,
                "decision_threshold": 0.11,
            }

    client = CounterPlatform()
    db_path = tmp_path / "multi.sqlite3"
    app = create_app({"DATABASE": db_path, "PLATFORM": lambda: client})
    web = app.test_client()

    proj_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    proj_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

    assert web.post("/settings", data={"endpoint_url": f"http://127.0.0.1:5001/projects/{proj_a}/champion/predict", "followup_seconds": "60"}).status_code == 303
    assert web.post("/predict", data=SAMPLE).status_code == 303
    assert "pred-1" in web.get("/").text

    assert web.post("/settings", data={"endpoint_url": f"http://127.0.0.1:5001/projects/{proj_b}/champion/predict", "followup_seconds": "60"}).status_code == 303
    html_b = web.get("/").text
    assert "pred-1" not in html_b
    assert web.post("/predict", data=SAMPLE).status_code == 303
    assert "pred-2" in web.get("/").text

    assert web.post("/settings", data={"endpoint_url": f"http://127.0.0.1:5001/projects/{proj_a}/champion/predict", "followup_seconds": "60"}).status_code == 303
    html_a = web.get("/").text
    assert "pred-1" in html_a and "pred-2" not in html_a


def test_settings_test_connection_endpoint(tmp_path):
    class StubPlatform:
        def test_connection(self):
            return {"ok": True, "checks": {"endpoint": {"ok": True, "status": "ok", "message": "OK"}}}

    app = create_app({"DATABASE": tmp_path / "api.sqlite3", "PLATFORM": StubPlatform})
    web = app.test_client()
    pid = "11111111-1111-4111-8111-111111111111"
    r_test = web.post("/api/settings/test", json={"endpoint_url": f"http://127.0.0.1:5001/projects/{pid}/champion/predict"})
    assert r_test.status_code == 200 and r_test.json["ok"] is True

    r_bad = web.post("/api/settings/test", json={"endpoint_url": "http://127.0.0.1:5001/bad-path"})
    assert r_bad.status_code == 422 and r_bad.json["ok"] is False


def _build_minimal_uci_csv(num_patients: int = 24) -> bytes:
    rows = []
    for i in range(num_patients):
        row = dict(SAMPLE)
        row["patient_nbr"] = str(1000 + i)
        row["readmitted"] = "<30" if i % 2 == 0 else "NO"
        row["num_medications"] = "18" if i % 3 == 0 else "10"
        rows.append(row)
    return pd.DataFrame(rows).to_csv(index=False).encode("utf-8")


def test_web_csv_upload_and_batch_replay_executes_and_saves_cases(tmp_path):
    class ReplayStubPlatform(FakePlatform):
        def __init__(self):
            super().__init__()
            self.key = "k"
            self.n = 0

        def predict(self, features):
            self.n += 1
            return {
                "prediction_id": f"replay-pred-{self.n}",
                "model_version_id": "v1-abcdef01",
                "prediction": "Readmission within 30 Days",
                "positive_class_probability": 0.33,
                "decision_threshold": 0.11,
            }

    client = ReplayStubPlatform()
    app = create_app({"DATABASE": tmp_path / "replay.sqlite3", "PLATFORM": lambda: client})
    web = app.test_client()

    # Non-CSV upload rejected
    bad = web.post("/api/replay/start", data={"csv_file": (io.BytesIO(b"hello"), "notes.txt"), "count": "2"}, content_type="multipart/form-data")
    assert bad.status_code == 422

    # Regular form POST > 32 KiB still blocked with 413
    oversized = web.post("/predict", data={"diag_1": "2" * (40 * 1024)})
    assert oversized.status_code == 413

    # Valid UCI CSV upload starts background replay and finishes
    csv_bytes = _build_minimal_uci_csv(36)
    start_resp = web.post(
        "/api/replay/start",
        data={
            "csv_file": (io.BytesIO(csv_bytes), "diabetic_data.csv"),
            "count": "4",
            "delay": "0",
            "workers": "2",
            "seed": "445",
            "align": "0",
            "align_offset": "0",
            "drill": "1",
        },
        content_type="multipart/form-data",
    )
    assert start_resp.status_code == 202

    deadline = time.monotonic() + 10
    status_data = {}
    while time.monotonic() < deadline:
        status_data = web.get("/api/replay/status").json
        if not status_data["running"]:
            break
        time.sleep(0.05)

    assert status_data["state"] == "completed"
    assert status_data["sent"] == 4
    assert status_data["failed"] == 0
    assert status_data["csv_name"] == "diabetic_data.csv"
    with database(app) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 4

    # Re-running without re-uploading reuses the saved CSV
    assert "diabetic_data.csv" in web.get("/replay").text
    reuse_resp = web.post(
        "/api/replay/start",
        data={"count": "2", "delay": "0", "workers": "1", "seed": "445", "align": "0", "align_offset": "0"},
        content_type="multipart/form-data",
    )
    assert reuse_resp.status_code == 202
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status_data = web.get("/api/replay/status").json
        if not status_data["running"]:
            break
        time.sleep(0.05)
    assert status_data["state"] == "completed" and status_data["sent"] == 2


def test_demo_reset_clears_cases_and_replay_state(tmp_path, monkeypatch):
    from settings_store import save_settings

    monkeypatch.setenv("MLOPS_ENDPOINT_URL", "http://127.0.0.1:5001/projects/proj-reset/champion/predict")
    monkeypatch.setenv("MLOPS_API_KEY", "test-key")
    platform = FakePlatform()
    app = create_app({
        "DATABASE": tmp_path / "reset.sqlite3",
        "UPLOAD_DIR": tmp_path / "uploads",
        "PLATFORM": lambda: platform,
    })
    web = app.test_client()

    assert 'id="reset-demo-settings"' in web.get("/settings").text
    assert 'id="replay-reset"' in web.get("/replay").text

    # Insert 2 cases with distinct prediction_ids
    counter = iter(("pred-reset-1", "pred-reset-2", "pred-reset-3"))
    monkeypatch.setattr(
        platform,
        "predict",
        lambda features: {
            "prediction_id": next(counter),
            "model_version_id": "ver-1",
            "prediction": "1",
            "probability": 0.42,
            "decision_threshold": 0.11,
        },
    )
    assert web.post("/predict", data=SAMPLE).status_code == 303
    assert web.post("/predict", data=SAMPLE).status_code == 303
    with database(app) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2

    # Save a CSV path in settings to verify default reset preserves it
    csv_file = tmp_path / "uploads" / "demo_saved.csv"
    csv_file.parent.mkdir(parents=True, exist_ok=True)
    csv_file.write_text("col\n1\n", encoding="utf-8")
    save_settings(app.config["DATABASE"], {"last_csv_path": str(csv_file), "last_csv_name": "demo_saved.csv"})

    resp = web.post("/api/demo/reset", json={"clear_csv": False})
    assert resp.status_code == 200
    payload = resp.json
    assert payload["ok"] is True
    assert payload["deleted_cases"] == 2
    assert payload["cleared_csv"] is False
    assert payload["job"]["state"] == "idle"
    with database(app) as db:
        assert db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0
    assert csv_file.is_file()

    # Next prediction starts back at HS-0001 (id=1)
    assert web.post("/predict", data=SAMPLE).status_code == 303
    with database(app) as db:
        row = db.execute("SELECT id FROM cases").fetchone()
        assert row["id"] == 1

    # Reset with clear_csv=True removes uploaded CSV too
    resp2 = web.post("/api/demo/reset", json={"clear_csv": True})
    assert resp2.status_code == 200
    assert resp2.json["cleared_csv"] is True
    assert not csv_file.exists()


def test_cases_table_paginates_20_rows_per_page(tmp_path, monkeypatch):
    monkeypatch.setenv("MLOPS_ENDPOINT_URL", "")
    monkeypatch.setenv("MLOPS_PROJECT_ID", "")
    app = create_app({"DATABASE": tmp_path / "pages.sqlite3"})
    with database(app) as db, db:
        db.executemany(
            """INSERT INTO cases(prediction_id, version, prediction, predicted_at, due, probability, outcome, project_id)
               VALUES (?, 'v', '1', '2026-01-01', '2099-01-01', ?, NULL, '')""",
            [(f"p-{i}", i / 100.0) for i in range(1, 26)],
        )
    web = app.test_client()

    page1 = web.get("/?sort=score").text
    assert "25 hồ sơ chưa có kết quả" in page1
    assert "Hiển thị 1–20 trên 25 hồ sơ" in page1
    assert "Trang 1 / 2" in page1
    assert page1.count('id="hs-') == 20
    assert "page=2&amp;sort=score" in page1

    page2 = web.get("/?page=2&sort=score").text
    assert "25 hồ sơ chưa có kết quả" in page2
    assert "Hiển thị 21–25 trên 25 hồ sơ" in page2
    assert "Trang 2 / 2" in page2
    assert page2.count('id="hs-') == 5
    assert "page=1&amp;sort=score" in page2
