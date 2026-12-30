"""HTTP client for the serving gateway and owner-scoped Control Plane / CT endpoints."""

from __future__ import annotations

import os
import time
from urllib.parse import urlparse
from uuid import UUID, uuid4

import requests

from settings_store import (
    DEFAULT_CONTROL_URL,
    DEFAULT_DASHBOARD_ORIGIN,
    DEFAULT_GATEWAY_URL,
    AppSettings,
)


class PlatformError(RuntimeError):
    pass


def validate_origin(value: str, *, label: str = "Địa chỉ nền tảng") -> str:
    raw = (value or "").strip()
    parsed = urlparse(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise PlatformError(f"{label} phải là URL gốc dạng http(s)://host[:port] không chứa đường dẫn hay thông tin đăng nhập.")
    return raw.rstrip("/")


class Platform:
    def __init__(self, settings: AppSettings | None = None):
        if settings is None:
            gateway_raw = os.getenv("MLOPS_GATEWAY_URL", DEFAULT_GATEWAY_URL)
            control_raw = os.getenv("MLOPS_CONTROL_URL", DEFAULT_CONTROL_URL)
            origin_raw = os.getenv("MLOPS_DASHBOARD_ORIGIN", DEFAULT_DASHBOARD_ORIGIN)
            project_raw = os.getenv("MLOPS_PROJECT_ID", "")
            api_key = os.getenv("MLOPS_API_KEY", "")
            owner_email = os.getenv("MLOPS_OWNER_EMAIL", "")
            owner_password = os.getenv("MLOPS_OWNER_PASSWORD", "")
            self._env_fallback = True
        else:
            gateway_raw = settings.gateway_url or DEFAULT_GATEWAY_URL
            control_raw = settings.control_url or DEFAULT_CONTROL_URL
            origin_raw = settings.dashboard_origin or DEFAULT_DASHBOARD_ORIGIN
            project_raw = settings.project_id or ""
            api_key = settings.api_key or ""
            owner_email = settings.owner_email or ""
            owner_password = settings.owner_password or ""
            self._env_fallback = False

        self.gateway = validate_origin(gateway_raw, label="Serving Gateway URL")
        self.control = validate_origin(control_raw, label="Control Plane URL")
        self.dashboard_origin = validate_origin(origin_raw, label="Dashboard Origin") if origin_raw.strip() else ""

        project_clean = project_raw.strip()
        if project_clean:
            try:
                self.project = str(UUID(project_clean))
            except ValueError:
                raise PlatformError("Project ID không đúng định dạng UUID. Hãy kiểm tra lại tại trang Cấu hình (/settings).") from None
            self.ct_path = f"/api/projects/{self.project}/ct"
        else:
            self.project = ""
            self.ct_path = ""

        self.key = api_key.strip()
        self.owner_email = owner_email.strip()
        self.owner_password = owner_password
        self.owner_token = None
        self.owner_token_expires = 0.0

    def _require_project(self) -> None:
        if not self.project:
            raise PlatformError("Chưa chọn Model Project. Hãy mở trang Cấu hình (/settings) để thiết lập kết nối.")

    def _credentials(self) -> tuple[str, str]:
        email = self.owner_email or (os.getenv("MLOPS_OWNER_EMAIL", "").strip() if self._env_fallback else "")
        password = self.owner_password or (os.getenv("MLOPS_OWNER_PASSWORD", "") if self._env_fallback else "")
        return email, password

    def request(self, method, origin, path, *, headers=None, payload=None, params=None):
        try:
            response = requests.request(
                method,
                origin + path,
                headers=headers,
                json=payload,
                params=params,
                timeout=(4, 35),
                allow_redirects=False,
            )
            if not 200 <= response.status_code < 300:
                detail = ""
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        detail = str(body.get("detail") or body.get("error") or "").strip()
                except Exception:
                    pass
                segment = path.strip("/").split("/")[-1] or path
                suffix = f" ({detail})" if detail else ""
                raise PlatformError(f"Nền tảng trả HTTP {response.status_code} cho {method} {segment}{suffix}.")
            return response.json()
        except (requests.ConnectionError, requests.Timeout):
            raise PlatformError(f"Không kết nối được tới {origin}.") from None
        except PlatformError:
            raise
        except requests.RequestException:
            raise PlatformError(f"Không nhận được phản hồi JSON hợp lệ từ {origin}.") from None

    def owner_headers(self):
        if time.monotonic() >= self.owner_token_expires:
            email, password = self._credentials()
            if not email or not password:
                raise PlatformError("Cần tài khoản chủ Project (Email và Mật khẩu) để đọc CT, tải danh sách Project và nộp nhãn.")
            auth_headers = {"X-Requested-With": "XMLHttpRequest"}
            if self.dashboard_origin:
                auth_headers["Origin"] = self.dashboard_origin
            result = self.request(
                "POST",
                self.control,
                "/api/auth/token/",
                headers=auth_headers,
                payload={"email": email, "password": password},
            )
            self.owner_token = result.get("access")
            if not self.owner_token:
                raise PlatformError("Đăng nhập chưa trả Bearer access token.")
            self.owner_token_expires = time.monotonic() + 12 * 60
        return {"Authorization": f"Bearer {self.owner_token}"}

    def list_projects(self) -> list[dict]:
        payload = self.request("GET", self.control, "/api/projects/", headers=self.owner_headers())
        items = payload.get("results", []) if isinstance(payload, dict) else payload
        projects = []
        for item in items if isinstance(items, list) else []:
            endpoint = item.get("active_endpoint") or {}
            projects.append({
                "id": str(item.get("id") or ""),
                "name": str(item.get("name") or item.get("id") or ""),
                "flavor": str(item.get("flavor") or ""),
                "status": str(item.get("status") or ""),
                "access_mode": str(item.get("access_mode") or ""),
                "running_version": str(endpoint.get("version_number") or endpoint.get("version_id") or ""),
                "has_active_endpoint": bool(endpoint),
            })
        return projects

    def test_connection(self) -> dict:
        checks: dict[str, dict] = {}
        email, password = self._credentials()

        # 1. Model Endpoint reachability
        if not self.project:
            checks["endpoint"] = {
                "ok": False,
                "status": "warn",
                "message": "Chưa nhập Model Endpoint URL.",
            }
        else:
            try:
                probe_path = f"/projects/{self.project}/champion/predict"
                probe_headers = {"X-API-Key": self.key} if self.key else (
                    self.owner_headers() if (email and password) else {}
                )
                resp = requests.request(
                    "GET",
                    self.gateway + probe_path,
                    headers=probe_headers,
                    timeout=(4, 10),
                    allow_redirects=False,
                )
                if resp.status_code < 500:
                    auth_note = "với API Key" if self.key else (
                        "với tài khoản hệ thống" if (email and password) else "công khai"
                    )
                    checks["endpoint"] = {
                        "ok": True,
                        "status": "ok",
                        "message": f"Dịch vụ dự đoán phản hồi tốt (HTTP {resp.status_code}, {auth_note}).",
                    }
                else:
                    checks["endpoint"] = {
                        "ok": False,
                        "status": "error",
                        "message": f"Endpoint trả lỗi máy chủ (HTTP {resp.status_code}).",
                    }
            except PlatformError as exc:
                checks["endpoint"] = {
                    "ok": False,
                    "status": "error",
                    "message": str(exc),
                }
            except requests.RequestException:
                checks["endpoint"] = {
                    "ok": False,
                    "status": "error",
                    "message": "Không kết nối được tới Model Endpoint URL đã nhập.",
                }

        # 2. Silent CT monitoring readiness (uses backend .env credentials; never leaks URL/email)
        if not (email and password):
            checks["monitoring"] = {
                "ok": True,
                "status": "warn",
                "message": "Chưa bật chức năng giám sát chất lượng (chế độ chỉ dự đoán).",
            }
        elif not self.project:
            checks["monitoring"] = {
                "ok": False,
                "status": "warn",
                "message": "Cần nhập Model Endpoint URL để kiểm tra trạng thái giám sát.",
            }
        else:
            try:
                self.owner_token = None
                self.owner_token_expires = 0.0
                overview = self.ct("overview")
                ct_note = (
                    f"đang hoạt động ({overview.get('mode')})"
                    if overview.get("configured")
                    else "chưa bật CT cho model này"
                )
                checks["monitoring"] = {
                    "ok": True,
                    "status": "ok" if overview.get("configured") else "warn",
                    "message": f"Kết nối giám sát CT thành công — {ct_note}.",
                }
            except PlatformError as exc:
                checks["monitoring"] = {
                    "ok": False,
                    "status": "error",
                    "message": f"Không đọc được trạng thái giám sát CT: {exc}",
                }

        overall_ok = all(item["status"] != "error" for item in checks.values()) and bool(self.project)
        return {"ok": overall_ok, "checks": checks}

    def predict(self, features):
        self._require_project()
        headers = {"X-API-Key": self.key} if self.key else {}
        if not headers:
            email, password = self._credentials()
            if email and password:
                headers = self.owner_headers()
        return self.request(
            "POST",
            self.gateway,
            f"/projects/{self.project}/champion/predict",
            headers=headers,
            payload={"features": features},
        )

    def ct(self, path, params=None):
        self._require_project()
        return self.request(
            "GET",
            self.control,
            f"{self.ct_path}/{path}/",
            headers=self.owner_headers(),
            params=params,
        )

    def send_item(self, item, label):
        self._require_project()
        return self.request(
            "POST",
            self.control,
            f"{self.ct_path}/label-requests/{item['request_id']}/feedback/",
            headers={**self.owner_headers(), "Idempotency-Key": str(item["item_id"])},
            payload={"item_id": item["item_id"], "label": label},
        )

    def upload(self, rows):
        self._require_project()
        return self.request(
            "POST",
            self.control,
            f"{self.ct_path}/feedback/upload/",
            headers={**self.owner_headers(), "Idempotency-Key": str(uuid4())},
            payload={"rows": rows},
        )

    def status(self, *, details=False):
        self._require_project()
        project = self.request("GET", self.control, f"/api/projects/{self.project}/", headers=self.owner_headers())
        serving_version = (project.get("active_endpoint") or {}).get("version_id")
        overview = self.ct("overview")
        data = {
            "configured": overview.get("configured"),
            "mode": overview.get("mode"),
            "project_name": project.get("name"),
            "champion": serving_version,
            "window": None,
            "requested": None,
            "received": None,
            "decision": None,
            "run": None,
            "progress": [],
        }
        if not data["configured"]:
            return data
        episode = overview["episode_key"]

        # Empty clock windows should not hide the latest window with traffic.
        page = self.ct("evidence-windows", {"episode_key": episode})
        for recent in page["results"]:
            if data["window"] is None or (not data["window"]["sample_count"] and recent["sample_count"]):
                data["window"] = {key: recent.get(key) for key in ("ordinal", "status", "sample_count", "starts_at", "ends_at")}
            if recent["status"] == "collecting" or not recent["sample_count"]:
                continue
            detail = self.ct(f"evidence-windows/{recent['id']}")
            if detail["decisions"]:
                latest = detail["decisions"][-1]
                if any(item.get("labels", {}).get("verify") for item in detail["decisions"]):
                    data["progress"].append("verify")
                if any(item["reason"] == "confirmed_harm" or item["action"] == "retrain" for item in detail["decisions"]):
                    data["progress"].append("trigger")
                data["decision"] = {
                    **{key: latest.get(key) for key in ("action", "reason", "decided_at")},
                    "window_ordinal": recent["ordinal"],
                }
                if details:
                    data["decision"]["labels"] = latest.get("labels")
                break
        inbox = self.ct("labeling-inbox", {"status": "all", "page_size": 1})
        data["requested"] = inbox["count"]
        data["received"] = inbox["counts"]["revealed"]
        if overview.get("latest_run"):
            run = self.ct(f"maintenance-runs/{overview['latest_run']['id']}")
            data["run"] = {"state": run["state"], "gate": (run.get("gate") or {}).get("status")}
            if details:
                data["run"]["steps"] = run["steps"]
                data["run"]["gate"] = run.get("gate")
                data["gate_checks"] = run.get("gate_checks") or (run.get("gate") or {}).get("checks")
            finished = {step["step"] for step in run["steps"] if step["status"] == "succeeded"}
            data["progress"] = ["verify", "trigger"]
            if "training" in finished:
                data["progress"].append("train")
            if "gate" in finished or (run.get("gate") or {}).get("status") in {"pass", "fail", "hold"}:
                data["progress"].append("gate")
            if run["state"] == "applied":
                data["progress"].append("cutover")
        return data
