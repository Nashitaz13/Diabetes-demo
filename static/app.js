document.querySelector('#record [aria-invalid="true"]')?.focus();

const today = document.querySelector("#today");
if (today) {
  const start = Date.parse(today.dataset.start);
  const clock = Date.parse(today.dataset.clock);
  const rate = 30 * 86400 / Number(today.dataset.seconds);
  const opened = performance.now();
  const queue = document.querySelector("#queue");
  const pending = [...document.querySelectorAll("[data-due]")];
  const format = new Intl.DateTimeFormat("en-GB", {dateStyle: "short", timeStyle: "short", timeZone: "UTC"});
  function tick() {
    const elapsed = performance.now() - opened;
    today.textContent = format.format(start + elapsed * rate).replace(",", "");
    for (let i = pending.length - 1; i >= 0; i--) {
      const row = pending[i];
      if (Date.parse(row.dataset.due) > clock + elapsed) continue;
      pending.splice(i, 1);
      const negative = row.querySelector('option[value="0"]');
      if (negative) {
        negative.disabled = false;
        negative.parentElement.removeAttribute("aria-describedby");
        row.querySelector(".hint")?.remove();
      }
      const badge = row.querySelector(".due");
      if (badge) {
        badge.hidden = false;
        if (queue) {
          const next = [...queue.rows].find(other => other !== row &&
            (!other.querySelector(".due:not([hidden])") || Number(other.dataset.score) < Number(row.dataset.score)));
          const focused = row.contains(document.activeElement) && document.activeElement;
          queue.insertBefore(row, next || null);
          if (focused) focused.focus({preventScroll: true});
        }
      }
      for (const status of row.querySelectorAll("[data-ready]")) status.textContent = status.dataset.ready;
    }
  }
  setInterval(tick, 250);
}

const feedback = document.querySelector("#feedback");
feedback?.addEventListener("click", async () => {
  feedback.disabled = true;
  const notice = feedback.closest("section")?.querySelector('[role="status"]') || document.querySelector('[role="status"]');
  if (notice) notice.textContent = "Đang gửi nhãn…";
  try {
    const response = await fetch("/ct/feedback", {method: "POST"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không đồng bộ được nhãn.");
    if (notice) {
      notice.textContent = `Lượt gửi này nhận ${data.accepted.toLocaleString("vi-VN")} nhãn, ${data.duplicate.toLocaleString("vi-VN")} trùng, ${data.late.toLocaleString("vi-VN")} quá hạn, ${data.invalid.toLocaleString("vi-VN")} không hợp lệ, ${data.not_found.toLocaleString("vi-VN")} không tìm thấy. Làm mới để xem số liệu.`;
    }
  } catch (error) {
    if (notice) notice.textContent = error.message;
  } finally {
    feedback.disabled = false;
  }
});

// Settings page: simplified Endpoint URL + API Key connection test
const settingsForm = document.querySelector("#settings-form");
if (settingsForm) {
  const testBtn = document.querySelector("#test-connection");
  const checkPanel = document.querySelector("#connection-results");
  const checkList = document.querySelector("#connection-checks");

  function collectSettingsPayload() {
    const data = new FormData(settingsForm);
    return {
      endpoint_url: String(data.get("endpoint_url") || "").trim(),
      api_key: String(data.get("api_key") || "").trim(),
      clear_api_key: data.get("clear_api_key") === "1",
    };
  }

  const CHECK_LABELS = {
    endpoint: "1. Kết nối mô hình",
    monitoring: "2. Giám sát chất lượng",
  };
  const STATUS_TEXT = {ok: "Đạt", warn: "Cảnh báo", error: "Lỗi"};

  testBtn?.addEventListener("click", async () => {
    testBtn.disabled = true;
    if (checkPanel) checkPanel.hidden = false;
    if (checkList) {
      checkList.innerHTML = "";
      const row = document.createElement("div");
      const dt = document.createElement("dt");
      dt.textContent = "Đang kiểm tra kết nối…";
      row.appendChild(dt);
      checkList.appendChild(row);
    }
    try {
      const response = await fetch("/api/settings/test", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(collectSettingsPayload()),
      });
      const data = await response.json();
      if (checkList) checkList.innerHTML = "";
      if (!response.ok && data.error) {
        const row = document.createElement("div");
        const dt = document.createElement("dt");
        const dd = document.createElement("dd");
        dt.textContent = data.error;
        dd.textContent = "Lỗi";
        dd.className = "status-error";
        row.append(dt, dd);
        checkList?.appendChild(row);
        return;
      }
      for (const [key, item] of Object.entries(data.checks || {})) {
        const row = document.createElement("div");
        const dt = document.createElement("dt");
        const strong = document.createElement("strong");
        strong.textContent = CHECK_LABELS[key] || key;
        const br = document.createElement("br");
        const detail = document.createTextNode(item.message || "");
        dt.append(strong, br, detail);
        const dd = document.createElement("dd");
        dd.textContent = STATUS_TEXT[item.status] || item.status;
        dd.className = `status-${item.status}`;
        row.append(dt, dd);
        checkList?.appendChild(row);
      }
    } catch (error) {
      if (checkList) {
        checkList.innerHTML = "";
        const row = document.createElement("div");
        const dt = document.createElement("dt");
        dt.textContent = error.message;
        const dd = document.createElement("dd");
        dd.textContent = "Lỗi";
        dd.className = "status-error";
        row.append(dt, dd);
        checkList.appendChild(row);
      }
    } finally {
      testBtn.disabled = false;
    }
  });

  const resetBtn = document.querySelector("#reset-demo-settings");
  const clearCsvBox = document.querySelector("#reset-clear-csv");
  const resetStatus = document.querySelector("#reset-demo-status");
  resetBtn?.addEventListener("click", async () => {
    const clearCsv = Boolean(clearCsvBox?.checked);
    const confirmMsg = clearCsv
      ? "Xóa toàn bộ hồ sơ theo dõi cục bộ, nhật ký phát lại và tệp CSV đã lưu?"
      : "Xóa toàn bộ hồ sơ theo dõi cục bộ và nhật ký phát lại để bắt đầu lại từ HS-0001?";
    if (!window.confirm(confirmMsg)) return;
    resetBtn.disabled = true;
    if (resetStatus) {
      resetStatus.hidden = false;
      resetStatus.className = "notice";
      resetStatus.textContent = "Đang xóa dữ liệu…";
    }
    try {
      const response = await fetch("/api/demo/reset", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({clear_csv: clearCsv}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Không đặt lại được dữ liệu demo.");
      if (resetStatus) {
        resetStatus.className = "notice status-ok";
        resetStatus.textContent = data.message || "Đã đặt lại dữ liệu demo.";
      }
      if (clearCsv && clearCsvBox) {
        clearCsvBox.closest("label")?.remove();
      }
    } catch (error) {
      if (resetStatus) {
        resetStatus.className = "notice error";
        resetStatus.textContent = error.message;
      }
    } finally {
      resetBtn.disabled = false;
    }
  });
}

// Replay page: CSV upload, start/stop & live status polling
const replayForm = document.querySelector("#replay-form");
if (replayForm) {
  const startBtn = document.querySelector("#replay-start");
  const stopBtn = document.querySelector("#replay-stop");
  const resetBtn = document.querySelector("#replay-reset");
  const resetStatus = document.querySelector("#replay-reset-status");
  const errorBox = document.querySelector("#replay-error");
  const badge = document.querySelector("#replay-badge");
  const note = document.querySelector("#replay-note");
  const progress = document.querySelector("#replay-progress");
  const csvLabel = document.querySelector("#replay-csv");
  const counts = document.querySelector("#replay-counts");
  const failed = document.querySelector("#replay-failed");
  const mode = document.querySelector("#replay-mode");
  const fbSummary = document.querySelector("#replay-feedback-summary");
  const logsBox = document.querySelector("#replay-logs");
  const savedCsvNote = document.querySelector("#saved-csv-note");
  let pollTimer = null;

  const STATE_LABELS = {
    idle: "Sẵn sàng",
    preparing: "Đang chuẩn bị",
    waiting_align: "Chờ căn lề UTC",
    running: "Đang chạy",
    syncing_feedback: "Đang đồng bộ nhãn",
    completed: "Hoàn tất",
    stopped: "Đã dừng",
    failed: "Thất bại",
  };

  function formatLog(item) {
    const t = item.utc ? `[${item.utc}] ` : "";
    if (item.event === "predict") {
      return `${t}predict=${item.prediction} version=${item.version} due=${item.outcome_available_at}`;
    }
    if (item.event === "feedback") {
      return `${t}feedback accepted=${item.accepted} duplicate=${item.duplicate} late=${item.late} invalid=${item.invalid}`;
    }
    return `${t}[${item.event || "info"}] ${item.message || JSON.stringify(item)}`;
  }

  function renderJob(job) {
    if (badge) {
      badge.textContent = STATE_LABELS[job.state] || job.state;
      badge.className = `state-badge state-${job.state}`;
    }
    if (note) note.textContent = job.status_note || "Chưa có lô phát lại nào trong phiên này.";
    if (progress) {
      progress.max = Math.max(1, Number(job.total || 1));
      progress.value = Number(job.sent || 0);
    }
    if (csvLabel) csvLabel.textContent = job.csv_name || "-";
    if (counts) counts.textContent = `${Number(job.sent || 0).toLocaleString("vi-VN")} / ${Number(job.total || 0).toLocaleString("vi-VN")}`;
    if (failed) failed.textContent = Number(job.failed || 0).toLocaleString("vi-VN");
    if (mode) mode.textContent = job.job_id ? (job.drill ? "Mô phỏng suy giảm (Drill)" : "Dữ liệu chuẩn (UCI)") : "-";
    if (fbSummary) {
      if (job.feedback_report) {
        const r = job.feedback_report;
        fbSummary.textContent = `Nhận ${r.accepted}, trùng ${r.duplicate}, quá hạn ${r.late}`;
      } else {
        fbSummary.textContent = "-";
      }
    }
    if (logsBox) {
      const lines = (job.logs || []).map(formatLog);
      logsBox.textContent = lines.length ? lines.join("\n") : "Chưa có sự kiện nào.";
      logsBox.scrollTop = logsBox.scrollHeight;
    }
    if (startBtn) startBtn.disabled = Boolean(job.running);
    if (stopBtn) stopBtn.disabled = !job.running;
    if (resetBtn) resetBtn.disabled = Boolean(job.running);
    if (job.csv_name && savedCsvNote) {
      savedCsvNote.textContent = `Tệp đã lưu sẵn: ${job.csv_name} (có thể để trống ô chọn tệp để dùng lại ngay).`;
    }
  }

  async function pollStatus() {
    try {
      const response = await fetch("/api/replay/status");
      if (!response.ok) return;
      const job = await response.json();
      renderJob(job);
      if (!job.running && pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    } catch {
      // Ignore transient polling failures
    }
  }

  function ensurePolling() {
    if (!pollTimer) {
      pollTimer = setInterval(pollStatus, 1200);
    }
  }

  replayForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (errorBox) {
      errorBox.hidden = true;
      errorBox.textContent = "";
    }
    if (startBtn) startBtn.disabled = true;
    try {
      const formData = new FormData(replayForm);
      const response = await fetch("/api/replay/start", {method: "POST", body: formData});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Không khởi chạy được lô phát lại.");
      renderJob(data);
      ensurePolling();
    } catch (error) {
      if (errorBox) {
        errorBox.textContent = error.message;
        errorBox.hidden = false;
      }
      if (startBtn) startBtn.disabled = false;
    }
  });

  stopBtn?.addEventListener("click", async () => {
    stopBtn.disabled = true;
    try {
      const response = await fetch("/api/replay/stop", {method: "POST"});
      if (response.ok) renderJob(await response.json());
    } finally {
      ensurePolling();
    }
  });

  resetBtn?.addEventListener("click", async () => {
    if (!window.confirm("Xóa toàn bộ hồ sơ theo dõi cục bộ và nhật ký phát lại để bắt đầu lại từ HS-0001?")) return;
    resetBtn.disabled = true;
    if (errorBox) {
      errorBox.hidden = true;
      errorBox.textContent = "";
    }
    if (resetStatus) {
      resetStatus.hidden = false;
      resetStatus.className = "notice";
      resetStatus.textContent = "Đang xóa dữ liệu…";
    }
    try {
      const response = await fetch("/api/demo/reset", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({clear_csv: false}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Không đặt lại được dữ liệu demo.");
      if (data.job) renderJob(data.job);
      if (resetStatus) {
        resetStatus.className = "notice status-ok";
        resetStatus.textContent = data.message || "Đã đặt lại dữ liệu demo.";
      }
    } catch (error) {
      if (resetStatus) {
        resetStatus.className = "notice error";
        resetStatus.textContent = error.message;
      }
    } finally {
      resetBtn.disabled = false;
    }
  });

  // Initial sync in case a job is already running when opening /replay
  pollStatus().then(() => {
    if (stopBtn && !stopBtn.disabled) ensurePolling();
  });
}
