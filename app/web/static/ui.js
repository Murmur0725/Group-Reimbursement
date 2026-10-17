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
