(function () {
  let backdrop = null;
  let pendingForm = null;

  function build() {
    if (backdrop) return;
    backdrop = document.createElement("div");
    backdrop.className = "confirm-backdrop";
    backdrop.hidden = true;
    backdrop.innerHTML = [
      '<div class="confirm-dialog" role="dialog" aria-modal="true" aria-labelledby="confirm-title">',
      '  <div class="confirm-icon" aria-hidden="true">!</div>',
      '  <h3 id="confirm-title">确认操作</h3>',
      '  <p class="confirm-message"></p>',
      '  <div class="confirm-actions">',
      '    <button type="button" class="btn btn-secondary" data-confirm-cancel>取消</button>',
      '    <button type="button" class="btn btn-danger" data-confirm-ok>确认</button>',
      "  </div>",
      "</div>",
    ].join("");
    document.body.appendChild(backdrop);

    backdrop.addEventListener("click", function (event) {
      if (event.target === backdrop || event.target.closest("[data-confirm-cancel]")) {
        close();
      }
    });

    backdrop.querySelector("[data-confirm-ok]").addEventListener("click", function () {
      const form = pendingForm;
      close();
      if (form) {
        form.dataset.confirmed = "1";
        form.submit();
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !backdrop.hidden) {
        close();
      }
    });
  }

  function open(message, form) {
    build();
    pendingForm = form;
    backdrop.querySelector(".confirm-message").textContent = message;
    backdrop.hidden = false;
    document.body.classList.add("has-modal");
    const cancel = backdrop.querySelector("[data-confirm-cancel]");
    if (cancel) cancel.focus();
  }

  function close() {
    if (!backdrop) return;
    backdrop.hidden = true;
    pendingForm = null;
    document.body.classList.remove("has-modal");
  }

  document.addEventListener("submit", function (event) {
    const form = event.target.closest("form[data-confirm]");
    if (!form || form.dataset.confirmed === "1") return;
    event.preventDefault();
    open(form.dataset.confirm || "确认执行此操作？", form);
  });
})();

(function () {
  let tooltip = null;

  function ensureTooltip() {
    if (tooltip) return tooltip;
    tooltip = document.createElement("div");
    tooltip.className = "invoice-tooltip";
    tooltip.setAttribute("aria-hidden", "true");
    tooltip.hidden = true;
    document.body.appendChild(tooltip);
    return tooltip;
  }

  function hide() {
    if (tooltip) tooltip.hidden = true;
  }

  function show(cell) {
    const raw = cell.dataset.invoiceNumbers || "";
    const numbers = raw
      .split(/\s*\/\s*|\n+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!numbers.length) return;

    const tip = ensureTooltip();
    tip.innerHTML = "";
    const title = document.createElement("div");
    title.className = "invoice-tooltip-title";
    title.textContent = numbers.length > 1 ? `发票号（${numbers.length} 个）` : "发票号";
    tip.appendChild(title);
    numbers.forEach((number) => {
      const line = document.createElement("div");
      line.className = "invoice-tooltip-value";
      line.textContent = number;
      tip.appendChild(line);
    });

    tip.hidden = false;
    const rect = cell.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const left = Math.max(
      12,
      Math.min(rect.left, window.innerWidth - tipRect.width - 12)
    );
    let top = rect.bottom + 8;
    if (top + tipRect.height > window.innerHeight - 12) {
      top = Math.max(12, rect.top - tipRect.height - 8);
    }
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  document.addEventListener("pointerover", function (event) {
    const cell = event.target.closest(".invoice-cell");
    if (cell) show(cell);
  });

  document.addEventListener("pointerout", function (event) {
    const cell = event.target.closest(".invoice-cell");
    if (cell) hide();
  });

  document.addEventListener("focusin", function (event) {
    const cell = event.target.closest(".invoice-cell");
    if (cell) show(cell);
  });

  document.addEventListener("focusout", function (event) {
    const cell = event.target.closest(".invoice-cell");
    if (cell) hide();
  });

  window.addEventListener("scroll", hide, true);
  window.addEventListener("resize", hide);
})();

(function () {
  const STORAGE_KEY = "reimburse:list-scroll";

  function currentPath() {
    return window.location.pathname + window.location.search;
  }

  function currentTable() {
    return document.querySelector(".table-wrap");
  }

  document.addEventListener("submit", function (event) {
    const form = event.target.closest("form.status-editor");
    if (!form) return;
    const table = currentTable();
    try {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          path: currentPath(),
          windowY: window.scrollY,
          tableTop: table ? table.scrollTop : 0,
        })
      );
    } catch (error) {
      /* sessionStorage may be unavailable; keep the normal reload. */
    }
  });

  function restoreScroll() {
    let raw;
    try {
      raw = sessionStorage.getItem(STORAGE_KEY);
    } catch (error) {
      return;
    }
    if (!raw) return;

    let state;
    try {
      state = JSON.parse(raw);
    } catch (error) {
      sessionStorage.removeItem(STORAGE_KEY);
      return;
    }
    if (!state || state.path !== currentPath()) return;
    sessionStorage.removeItem(STORAGE_KEY);

    const table = currentTable();
    const apply = function () {
      if (table && typeof state.tableTop === "number") {
        table.scrollTop = state.tableTop;
      }
      if (typeof state.windowY === "number") {
        window.scrollTo(0, state.windowY);
      }
    };

    apply();
    requestAnimationFrame(apply);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", restoreScroll);
  } else {
    restoreScroll();
  }
})();
