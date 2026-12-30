"""SQLite-backed demo settings with local API key encryption and .env backend config.

Infrastructure & owner credentials (control_url, dashboard_origin, owner_email,
owner_password) are loaded strictly from process environment / .env so they are
never exposed or editable from the hospital web interface.
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

from secret_box import decrypt_secret, encrypt_secret, key_path_for, load_or_create_key

DEFAULT_GATEWAY_URL = "http://127.0.0.1:5001"
DEFAULT_CONTROL_URL = "http://127.0.0.1:8000"
DEFAULT_DASHBOARD_ORIGIN = "http://localhost:5173"
DEFAULT_FOLLOWUP_SECONDS = 60

_ENDPOINT_PATH_RE = re.compile(r"^/projects/([0-9a-fA-F-]+)/champion/predict/?$")

SECRET_KEYS = {"api_key"}
PLAIN_KEYS = {
    "endpoint_url",
    "gateway_url",
    "project_id",
    "followup_seconds",
    "last_csv_path",
    "last_csv_name",
}
ALL_KEYS = PLAIN_KEYS | SECRET_KEYS


def load_dotenv_file(env_path: Path | str) -> None:
    """Minimal zero-dependency .env loader (does not override existing env vars)."""
    path = Path(env_path)
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def build_endpoint_url(gateway_url: str, project_id: str) -> str:
    base = (gateway_url or "").strip().rstrip("/")
    pid = (project_id or "").strip()
    if not base or not pid:
        return ""
    return f"{base}/projects/{pid}/champion/predict"


def parse_endpoint_url(raw: str) -> tuple[str, str]:
    """Parse a model deployment Endpoint URL into (gateway_origin, project_uuid)."""
    value = (raw or "").strip()
    if not value:
        return "", ""
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Endpoint URL phải có dạng http(s)://host[:port]/projects/<project_id>/champion/predict."
        )
    match = _ENDPOINT_PATH_RE.match(parsed.path)
    if not match:
        raise ValueError(
            "Endpoint URL phải kết thúc bằng /projects/<project_id>/champion/predict."
        )
    project_id = validate_project_id(match.group(1))
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin, project_id


def validate_project_id(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    try:
        return str(UUID(cleaned))
    except ValueError as exc:
        raise ValueError(
            "Project ID phải là UUID hợp lệ (ví dụ 550e8400-e29b-41d4-a716-446655440000)."
        ) from exc


@dataclass(frozen=True)
class AppSettings:
    gateway_url: str = DEFAULT_GATEWAY_URL
    control_url: str = DEFAULT_CONTROL_URL
    dashboard_origin: str = DEFAULT_DASHBOARD_ORIGIN
    project_id: str = ""
    api_key: str = ""
    owner_email: str = ""
    owner_password: str = ""
    followup_seconds: int = DEFAULT_FOLLOWUP_SECONDS
    last_csv_path: str = ""
    last_csv_name: str = ""

    @property
    def endpoint_url(self) -> str:
        return build_endpoint_url(self.gateway_url, self.project_id)

    @property
    def is_configured(self) -> bool:
        return bool(self.gateway_url and self.project_id)

    @property
    def has_owner_credentials(self) -> bool:
        return bool(self.owner_email and self.owner_password)

    def with_overrides(self, **kwargs) -> "AppSettings":
        return replace(self, **kwargs)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_settings_table(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )


def _env_defaults(default_followup: int | None = None) -> AppSettings:
    raw_followup = os.getenv("FOLLOWUP_SECONDS", "")
    followup = default_followup if default_followup is not None else DEFAULT_FOLLOWUP_SECONDS
    if raw_followup.strip():
        try:
            parsed = int(raw_followup)
            if parsed > 0:
                followup = parsed
        except ValueError:
            pass

    gateway_url = (os.getenv("MLOPS_GATEWAY_URL") or DEFAULT_GATEWAY_URL).strip()
    project_id = os.getenv("MLOPS_PROJECT_ID", "").strip()
    endpoint_env = os.getenv("MLOPS_ENDPOINT_URL", "").strip()
    if endpoint_env:
        try:
            gateway_url, project_id = parse_endpoint_url(endpoint_env)
        except ValueError:
            pass

    csv_env = os.getenv("DIABETES_CSV", "").strip()
    return AppSettings(
        gateway_url=gateway_url,
        control_url=(os.getenv("MLOPS_CONTROL_URL") or DEFAULT_CONTROL_URL).strip(),
        dashboard_origin=(os.getenv("MLOPS_DASHBOARD_ORIGIN") or DEFAULT_DASHBOARD_ORIGIN).strip(),
        project_id=project_id,
        api_key=os.getenv("MLOPS_API_KEY", "").strip(),
        owner_email=os.getenv("MLOPS_OWNER_EMAIL", "").strip(),
        owner_password=os.getenv("MLOPS_OWNER_PASSWORD", ""),
        followup_seconds=followup,
        last_csv_path=csv_env,
        last_csv_name=Path(csv_env).name if csv_env else "",
    )


def load_settings(db_path: Path | str, *, default_followup: int | None = None) -> AppSettings:
    """Load effective settings: Web-editable fields from SQLite > .env/env > defaults.

    control_url, dashboard_origin, owner_email, and owner_password always come from .env/env.
    """
    base = _env_defaults(default_followup=default_followup)
    path = Path(db_path)
    stored: dict[str, str] = {}
    if path.is_file():
        with closing(sqlite3.connect(path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            ensure_settings_table(db)
            rows = db.execute("SELECT key, value FROM app_settings").fetchall()
            stored = {row["key"]: row["value"] for row in rows if row["key"] in ALL_KEYS}

    if not stored:
        return base

    master_key: bytes | None = None
    if stored.get("api_key") and key_path_for(path).is_file():
        master_key = load_or_create_key(path)

    gateway_url = base.gateway_url
    project_id = base.project_id

    if "endpoint_url" in stored:
        raw_ep = stored["endpoint_url"].strip()
        if raw_ep:
            try:
                gateway_url, project_id = parse_endpoint_url(raw_ep)
            except ValueError:
                pass
        else:
            project_id = ""
    else:
        if "gateway_url" in stored and stored["gateway_url"].strip():
            gateway_url = stored["gateway_url"].strip()
        if "project_id" in stored:
            project_id = stored["project_id"].strip()

    if "api_key" in stored:
        api_key = "" if (not stored["api_key"] or master_key is None) else decrypt_secret(master_key, stored["api_key"])
    else:
        api_key = base.api_key

    followup = base.followup_seconds
    if "followup_seconds" in stored:
        try:
            parsed = int(stored["followup_seconds"])
            if parsed > 0:
                followup = parsed
        except ValueError:
            pass

    return AppSettings(
        gateway_url=gateway_url or DEFAULT_GATEWAY_URL,
        control_url=base.control_url,
        dashboard_origin=base.dashboard_origin,
        project_id=project_id,
        api_key=api_key,
        owner_email=base.owner_email,
        owner_password=base.owner_password,
        followup_seconds=followup,
        last_csv_path=stored.get("last_csv_path", base.last_csv_path),
        last_csv_name=stored.get("last_csv_name", base.last_csv_name),
    )


def save_settings(
    db_path: Path | str,
    updates: dict[str, object],
    *,
    clear_api_key: bool = False,
) -> AppSettings:
    """Persist Web-editable settings into SQLite, encrypting API Key with the local key file."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = _utc_now()
    to_write: dict[str, str] = {}

    for key in PLAIN_KEYS:
        if key in updates and updates[key] is not None:
            to_write[key] = str(updates[key]).strip()

    if clear_api_key:
        to_write["api_key"] = ""
    elif "api_key" in updates and str(updates["api_key"]).strip():
        master_key = load_or_create_key(path)
        to_write["api_key"] = encrypt_secret(master_key, str(updates["api_key"]).strip())

    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        ensure_settings_table(db)
        db.executemany(
            """INSERT INTO app_settings (key, value, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
            [(key, value, stamp) for key, value in to_write.items()],
        )

    return load_settings(path)


def public_view(settings: AppSettings) -> dict[str, object]:
    """Return a template/JSON-safe projection that never exposes secrets or backend URLs."""
    return {
        "endpoint_url": settings.endpoint_url,
        "has_api_key": bool(settings.api_key),
        "followup_seconds": settings.followup_seconds,
        "last_csv_name": settings.last_csv_name,
        "has_saved_csv": bool(settings.last_csv_path and Path(settings.last_csv_path).is_file()),
        "is_configured": settings.is_configured,
        "ct_backend_ready": settings.has_owner_credentials,
    }
