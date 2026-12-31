"""Shared batch replay logic and background job manager for Web UI and CLI."""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd

from features import InvalidRecord, transform
from platform_api import PlatformError
from preprocessing import calibration_partitions, preprocess_uci_diabetes_data


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def simulated_outcome(features: dict, observed: int) -> int:
    """Planned concept drift drill rule used to test CT detection and retraining."""
    if features["had_inpatient_days"] == 0 and features["num_medications"] >= 16:
        return 1
    return observed


def prepare_replay_batch(
    csv_path: Path | str,
    *,
    count: int,
    seed: int = 445,
    drill: bool = False,
) -> tuple[list[tuple[dict, int]], dict]:
    """Read raw UCI CSV, extract the patient-disjoint replay partition, and build cases."""
    path = Path(csv_path)
    if not path.is_file():
        raise PlatformError("Không tìm thấy tệp CSV phát lại.")
    try:
        dataset = pd.read_csv(path, keep_default_na=False)
    except Exception as exc:
        raise PlatformError(f"Không đọc được tệp CSV: {exc}") from None

    try:
        prepared = preprocess_uci_diabetes_data(dataset)
        eligible = calibration_partitions(prepared, seed)["replay"]
    except ValueError as exc:
        raise PlatformError(str(exc)) from None

    eligible = eligible.sample(frac=1, random_state=seed)
    batch: list[tuple[dict, int]] = []
    skipped = 0
    for index in eligible.index:
        try:
            features = transform(dataset.loc[index].to_dict())
        except InvalidRecord:
            skipped += 1
            continue  # The manual form and replay reject the same out-of-domain rows.
        label = int(eligible.loc[index, "readmit_30_days"])
        batch.append((features, simulated_outcome(features, label) if drill else label))
        if len(batch) == count:
            break

    if len(batch) != count:
        raise PlatformError(
            f"Tập Replay chỉ có {len(batch)} hồ sơ hợp lệ, không đủ {count} hồ sơ yêu cầu."
        )
    return batch, {"total_rows": len(dataset), "replay_pool": len(eligible), "skipped": skipped}


def run_replay_batch(
    batch: list[tuple[dict, int]],
    *,
    score_fn,
    client,
    delay: float = 60.0,
    workers: int = 4,
    align: int = 0,
    align_offset: int = 0,
    stop_event: threading.Event | None = None,
    on_state=None,
    on_receipt=None,
    on_error=None,
) -> dict:
    """Dispatch a prepared replay batch concurrently, honoring optional UTC alignment and stop signals."""
    if align > 0:
        wait_seconds = (align_offset - time.time()) % align + 3
        if on_state:
            on_state("waiting_align", f"Đang chờ căn lề cửa sổ UTC ({int(wait_seconds)} giây)…")
        if stop_event is not None:
            if stop_event.wait(timeout=wait_seconds):
                return {"sent": 0, "failed": 0, "stopped": True}
        else:
            time.sleep(wait_seconds)

    if not client.key and getattr(client, "owner_email", "") and getattr(client, "owner_password", ""):
        client.owner_headers()

    if on_state:
        on_state("running", "Đang gửi lô dự đoán…")

    sent = 0
    failed = 0
    stopped = False

    def send_one(case: tuple[dict, int]) -> dict:
        features, label = case
        arrives = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")
        result = score_fn(client, features, label, arrives)
        return {
            "prediction": result["prediction_id"][:8],
            "version": result["model_version_id"][:8],
            "outcome_available_at": arrives,
            "utc": _utc_now(),
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        if stop_event is None:
            for receipt in pool.map(send_one, batch):
                sent += 1
                if on_receipt:
                    on_receipt(receipt)
        else:
            iterator = iter(batch)
            in_flight = {}

            def fill():
                while len(in_flight) < workers and not stop_event.is_set():
                    try:
                        case = next(iterator)
                    except StopIteration:
                        break
                    in_flight[pool.submit(send_one, case)] = True

            fill()
            while in_flight:
                done = next(as_completed(list(in_flight)))
                in_flight.pop(done, None)
                try:
                    receipt = done.result()
                    sent += 1
                    if on_receipt:
                        on_receipt(receipt)
                except Exception as exc:
                    failed += 1
                    if on_error:
                        on_error(str(exc))
                if stop_event.is_set():
                    stopped = True
                else:
                    fill()

    return {"sent": sent, "failed": failed, "stopped": stopped}


class ReplayJobManager:
    """Single-flight background manager for Web-triggered batch replay jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict = self._initial_state()

    @staticmethod
    def _initial_state() -> dict:
        return {
            "job_id": None,
            "state": "idle",
            "status_note": "",
            "csv_name": "",
            "total": 0,
            "sent": 0,
            "failed": 0,
            "drill": False,
            "delay": 60,
            "auto_feedback": False,
            "started_at": None,
            "finished_at": None,
            "error": "",
            "feedback_report": None,
            "logs": deque(maxlen=50),
        }

    def reset(self) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise PlatformError("Đang có một lô phát lại chạy. Hãy bấm Dừng trước khi xóa dữ liệu.")
            self._stop_event = threading.Event()
            self._state = self._initial_state()
            return {
                **{k: v for k, v in self._state.items() if k != "logs"},
                "logs": [],
                "running": False,
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                **{k: v for k, v in self._state.items() if k != "logs"},
                "logs": list(self._state["logs"]),
                "running": self._thread is not None and self._thread.is_alive(),
            }

    def stop(self) -> bool:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._stop_event.set()
            self._state["status_note"] = "Đang dừng lô sau các yêu cầu đang gửi dở…"
            return True

    def start(
        self,
        *,
        csv_path: Path | str,
        csv_name: str,
        count: int,
        delay: float,
        workers: int,
        seed: int,
        align: int,
        align_offset: int,
        drill: bool,
        auto_feedback: bool,
        client,
        score_fn,
        feedback_fn,
    ) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise PlatformError("Đang có một lô phát lại chạy. Hãy chờ hoàn tất hoặc bấm Dừng trước.")
            self._stop_event = threading.Event()
            job_id = str(uuid4())[:8]
            self._state = {
                "job_id": job_id,
                "state": "preparing",
                "status_note": "Đang đọc CSV và tách phân vùng Replay…",
                "csv_name": csv_name,
                "total": count,
                "sent": 0,
                "failed": 0,
                "drill": drill,
                "delay": delay,
                "auto_feedback": auto_feedback,
                "started_at": _utc_now(),
                "finished_at": None,
                "error": "",
                "feedback_report": None,
                "logs": deque(maxlen=50),
            }
            thread = threading.Thread(
                target=self._run,
                kwargs={
                    "csv_path": Path(csv_path),
                    "count": count,
                    "delay": delay,
                    "workers": workers,
                    "seed": seed,
                    "align": align,
                    "align_offset": align_offset,
                    "drill": drill,
                    "auto_feedback": auto_feedback,
                    "client": client,
                    "score_fn": score_fn,
                    "feedback_fn": feedback_fn,
                },
                daemon=True,
                name=f"replay-{job_id}",
            )
            self._thread = thread
            thread.start()
        return self.snapshot()

    def _append_log(self, entry: dict) -> None:
        with self._lock:
            self._state["logs"].append(entry)

    def _run(
        self,
        *,
        csv_path: Path,
        count: int,
        delay: float,
        workers: int,
        seed: int,
        align: int,
        align_offset: int,
        drill: bool,
        auto_feedback: bool,
        client,
        score_fn,
        feedback_fn,
    ) -> None:
        try:
            batch, stats = prepare_replay_batch(csv_path, count=count, seed=seed, drill=drill)
            self._append_log({
                "utc": _utc_now(),
                "event": "prepared",
                "message": f"Chuẩn bị xong {len(batch)} hồ sơ từ {stats['replay_pool']} ca Replay (bỏ qua {stats['skipped']} dòng ngoài miền).",
            })

            def on_state(state: str, note: str) -> None:
                with self._lock:
                    self._state["state"] = state
                    self._state["status_note"] = note

            def on_receipt(receipt: dict) -> None:
                with self._lock:
                    self._state["sent"] += 1
                    self._state["logs"].append({"event": "predict", **receipt})

            def on_error(err: str) -> None:
                with self._lock:
                    self._state["failed"] += 1
                    self._state["logs"].append({"utc": _utc_now(), "event": "error", "message": err})

            summary = run_replay_batch(
                batch,
                score_fn=score_fn,
                client=client,
                delay=delay,
                workers=workers,
                align=align,
                align_offset=align_offset,
                stop_event=self._stop_event,
                on_state=on_state,
                on_receipt=on_receipt,
                on_error=on_error,
            )

            if summary["stopped"]:
                with self._lock:
                    self._state["state"] = "stopped"
                    self._state["status_note"] = f"Đã dừng theo yêu cầu sau khi gửi {summary['sent']} hồ sơ."
                    self._state["finished_at"] = _utc_now()
                return

            if auto_feedback and summary["sent"] > 0 and not self._stop_event.is_set():
                wait_for = max(0.0, float(delay))
                if wait_for > 0:
                    on_state("syncing_feedback", f"Đang chờ {int(wait_for)} giây để nhãn đến hạn rồi đồng bộ…")
                    if self._stop_event.wait(timeout=wait_for + 1):
                        with self._lock:
                            self._state["state"] = "stopped"
                            self._state["status_note"] = "Đã dừng trước khi đồng bộ nhãn."
                            self._state["finished_at"] = _utc_now()
                        return
                on_state("syncing_feedback", "Đang đồng bộ nhãn đã đến hạn lên nền tảng…")
                try:
                    report = feedback_fn(client)
                    with self._lock:
                        self._state["feedback_report"] = report
                        self._state["logs"].append({"utc": _utc_now(), "event": "feedback", **report})
                except Exception as exc:
                    self._append_log({"utc": _utc_now(), "event": "feedback_error", "message": str(exc)})

            with self._lock:
                self._state["state"] = "completed"
                self._state["status_note"] = f"Hoàn tất: gửi thành công {summary['sent']}/{count} hồ sơ ({summary['failed']} lỗi)."
                self._state["finished_at"] = _utc_now()
        except Exception as exc:
            with self._lock:
                self._state["state"] = "failed"
                self._state["error"] = str(exc)
                self._state["status_note"] = f"Thất bại: {exc}"
                self._state["finished_at"] = _utc_now()
                self._state["logs"].append({"utc": _utc_now(), "event": "error", "message": str(exc)})
