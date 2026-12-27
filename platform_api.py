"""HTTP client for the serving gateway and owner-scoped CT endpoints."""
import os
import time
from urllib.parse import urlparse
from uuid import UUID, uuid4

import requests


class PlatformError(RuntimeError):
    pass


def local_origin(value):
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
    ):
        raise PlatformError("Địa chỉ nền tảng phải là URL loopback local.")
    return value.rstrip("/")


class Platform:
    def __init__(self):
        self.gateway = local_origin(os.getenv("MLOPS_GATEWAY_URL", "http://127.0.0.1:5001"))
        self.control = local_origin(os.getenv("MLOPS_CONTROL_URL", "http://127.0.0.1:8000"))
        try:
            self.project = str(UUID(os.getenv("MLOPS_PROJECT_ID", "")))
        except ValueError:
            raise PlatformError("Cần đặt MLOPS_PROJECT_ID cho Project Diabetes-Logreg.") from None
        self.ct_path = f"/api/projects/{self.project}/ct"
        self.key = os.getenv("MLOPS_API_KEY")
        self.owner_token = None
        self.owner_token_expires = 0

    def request(self, method, origin, path, *, headers=None, payload=None, params=None):
        try:
            response = requests.request(
                method, origin + path, headers=headers, json=payload, params=params,
                timeout=(4, 35), allow_redirects=False,
            )
            if not 200 <= response.status_code < 300:
                raise PlatformError(f"Nền tảng trả HTTP {response.status_code} cho {method} {path.rsplit('/', 2)[-2]}.")
            return response.json()
        except (requests.ConnectionError, requests.Timeout):
            raise PlatformError("Không kết nối được với API nền tảng cục bộ.") from None
        except requests.RequestException:
            raise PlatformError("Không nhận được phản hồi JSON từ nền tảng local.") from None

    def owner_headers(self):
        if time.monotonic() >= self.owner_token_expires:
            email = os.getenv("MLOPS_OWNER_EMAIL")
            password = os.getenv("MLOPS_OWNER_PASSWORD")
            if not email or not password:
                raise PlatformError("Cần tài khoản chủ Project để đọc CT và nộp nhãn.")
            result = self.request(
                "POST", self.control, "/api/auth/token/",
                headers={"Origin": "http://localhost:5173", "X-Requested-With": "XMLHttpRequest"},
                payload={"email": email, "password": password},
            )
            self.owner_token = result.get("access")
            if not self.owner_token:
                raise PlatformError("Đăng nhập chưa trả Bearer access token.")
            self.owner_token_expires = time.monotonic() + 12 * 60
        return {"Authorization": f"Bearer {self.owner_token}"}

    def predict(self, features):
        headers = {"X-API-Key": self.key} if self.key else {}
        if not headers and os.getenv("MLOPS_OWNER_EMAIL") and os.getenv("MLOPS_OWNER_PASSWORD"):
            headers = self.owner_headers()
        return self.request("POST", self.gateway, f"/projects/{self.project}/champion/predict",
                            headers=headers, payload={"features": features})

    def ct(self, path, params=None):
        return self.request("GET", self.control, f"{self.ct_path}/{path}/",
                            headers=self.owner_headers(), params=params)

    def send_item(self, item, label):
        return self.request("POST", self.control, f"{self.ct_path}/label-requests/{item['request_id']}/feedback/",
                            headers={**self.owner_headers(), "Idempotency-Key": str(item["item_id"])},
                            payload={"item_id": item["item_id"], "label": label})

    def upload(self, rows):
        return self.request("POST", self.control, f"{self.ct_path}/feedback/upload/",
                            headers={**self.owner_headers(), "Idempotency-Key": str(uuid4())},
                            payload={"rows": rows})

    def status(self, *, details=False):
        project = self.request("GET", self.control, f"/api/projects/{self.project}/", headers=self.owner_headers())
        serving_version = (project.get("active_endpoint") or {}).get("version_id")
        overview = self.ct("overview")
        data = {"configured": overview.get("configured"), "mode": overview.get("mode"),
                "champion": serving_version, "window": None,
                "requested": None, "received": None, "decision": None, "run": None, "progress": []}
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
