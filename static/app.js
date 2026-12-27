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
  const notice = document.querySelector('[role="status"]');
  notice.textContent = "Đang gửi nhãn…";
  try {
    const response = await fetch("/ct/feedback", {method: "POST"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    notice.textContent = `Lượt gửi này nhận ${data.accepted.toLocaleString("vi-VN")} nhãn, ${data.duplicate.toLocaleString("vi-VN")} trùng, ${data.late.toLocaleString("vi-VN")} quá hạn, ${data.invalid.toLocaleString("vi-VN")} không hợp lệ, ${data.not_found.toLocaleString("vi-VN")} không tìm thấy. Làm mới để xem số liệu.`;
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    feedback.disabled = false;
  }
});
