function updateBatchStatus(target, job) {
  if (!target) return;

  const statusList = target.closest(".batch-status-list");
  if (statusList) {
    statusList.hidden = false;
    statusList.style.display = "block";
  }
  target.hidden = false;
  target.classList.add("is-visible");

  const text = target.querySelector(".batch-status-text");
  const progress = target.querySelector("progress");
  const files = target.querySelector(".batch-status-files");
  const total = job.total || Number(target.dataset.total || 0);
  const max = total || 1;

  if (progress) {
    progress.max = max;
    progress.value = Math.min(job.processed || 0, max);
  }

  const statusText = {
    queued: "等待处理",
    running: "处理中",
    completed: "处理完成",
    failed: "处理失败",
  }[job.status] || job.status;

  if (text) {
    const skipText = job.skipped ? `，跳过 ${job.skipped} 条` : "";
    text.textContent = `${job.title}：${statusText}，已处理 ${job.processed || 0}/${total} 条${skipText}。${job.message || ""}`;
  }

  if (files) {
    files.innerHTML = "";
    if (job.files && job.files.length > 0) {
      for (const file of job.files) {
        const link = document.createElement("a");
        link.href = file.download_url;
        link.textContent = file.file_name;
        files.appendChild(link);
      }
    }
  }

  target.classList.toggle("is-running", job.status === "queued" || job.status === "running");
  target.classList.toggle("is-failed", job.status === "failed");
  target.classList.toggle("is-completed", job.status === "completed");
}

async function pollBatchJob(jobId, target, options = {}) {
  const statusUrl = options.statusUrl || `/actions/batch-jobs/${jobId}`;
  while (true) {
    const response = await fetch(statusUrl);
    if (!response.ok) {
      throw new Error("无法读取任务状态");
    }
    const job = await response.json();
    updateBatchStatus(target, job);
    if (job.status === "queued" || job.status === "running") {
      await new Promise((resolve) => window.setTimeout(resolve, 500));
      continue;
    }
    if (typeof options.onDone === "function") {
      options.onDone(job);
    }
    return job;
  }
}

function warningCheckboxes() {
  return document.querySelectorAll('input[type="checkbox"][name="notion_page_ids"]');
}

function updateWarningSelectedCount() {
  const countLabel = document.getElementById("warning-selected-count");
  if (!countLabel) return;
  const selected = Array.from(warningCheckboxes()).filter((box) => box.checked).length;
  countLabel.textContent = `已选 ${selected} 条`;
}

document.addEventListener("change", (event) => {
  const master = event.target.closest("[data-select-all]");
  if (master) {
    const name = master.dataset.selectAll;
    document.querySelectorAll(`input[type="checkbox"][name="${name}"]`).forEach((box) => {
      box.checked = master.checked;
    });
  }
  if (event.target.matches('input[type="checkbox"][name="notion_page_ids"], [data-select-all]')) {
    const boxes = warningCheckboxes();
    const master = document.getElementById("warning-select-all");
    if (master && boxes.length) {
      master.checked = Array.from(boxes).every((box) => box.checked);
    }
    updateWarningSelectedCount();
  }
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("#warning-export-form");
  if (!form) return;
  event.preventDefault();

  const selected = Array.from(warningCheckboxes()).filter((box) => box.checked);
  if (selected.length === 0) {
    window.alert("请先勾选要导出的报销单");
    return;
  }

  const button = form.querySelector("button[type='submit']");
  const target = document.getElementById("warning-export-status");
  const originalLabel = button ? button.textContent : "导出 Excel";
  if (button) {
    button.disabled = true;
    button.textContent = "正在导出…";
  }

  const body = new FormData();
  selected.forEach((box) => body.append("notion_page_ids", box.value));

  try {
    const response = await fetch("/warnings/export-excel", { method: "POST", body });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const detail = payload.detail;
      throw new Error(typeof detail === "string" ? detail : "无法开始导出");
    }
    const job = await response.json();
    updateBatchStatus(target, job);
    await pollBatchJob(job.id, target, {
      statusUrl: `/warnings/export-jobs/${job.id}`,
      onDone(doneJob) {
        if (doneJob.status === "completed" && doneJob.download_url) {
          const link = document.createElement("a");
          link.href = doneJob.download_url;
          link.download = doneJob.file_name || "stale-warnings.xlsx";
          document.body.appendChild(link);
          link.click();
          link.remove();
        }
      },
    });
  } catch (error) {
    if (target) {
      target.hidden = false;
      target.classList.add("is-visible", "is-failed");
      const text = target.querySelector(".batch-status-text");
      if (text) text.textContent = error.message;
    } else {
      window.alert(error.message);
    }
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }
});

document.addEventListener("DOMContentLoaded", updateWarningSelectedCount);

document.addEventListener("submit", async (event) => {
  const form = event.target.closest(".batch-job-form");
  if (!form) return;

  event.preventDefault();
  const target = document.getElementById(form.dataset.statusTarget);
  const button = form.querySelector("button");
  if (button) button.disabled = true;

  try {
    const response = await fetch(form.dataset.jobUrl, { method: "POST" });
    if (!response.ok) {
      throw new Error("无法启动批量任务");
    }
    const job = await response.json();
    updateBatchStatus(target, job);
    await pollBatchJob(job.id, target);
  } catch (error) {
    if (target) {
      const text = target.querySelector(".batch-status-text");
      if (text) text.textContent = error.message;
      target.classList.add("is-failed");
    }
  } finally {
    if (button) button.disabled = false;
  }
});
