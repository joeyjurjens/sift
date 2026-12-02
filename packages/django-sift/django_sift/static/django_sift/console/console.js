// The search console's small shared behaviours, on plain HTML:
// - forms marked data-sift-dirty say when they have unsaved changes (in
//   their save bar) and warn before leaving with them;
// - buttons with data-confirm ask before they submit.
(() => {
  "use strict";

  for (const form of document.querySelectorAll("form[data-sift-dirty]")) {
    const bar = form.querySelector("[data-sift-savebar]");
    const status = bar?.querySelector(".sift-savebar-status");
    let dirty = false;
    let leaving = false;
    const mark = () => {
      if (dirty) return;
      dirty = true;
      if (bar) bar.dataset.dirty = "true";
      if (status) status.textContent = status.dataset.dirty;
    };
    form.addEventListener("input", mark);
    form.addEventListener("change", mark);
    form.addEventListener("submit", () => {
      leaving = true;
    });
    window.addEventListener("beforeunload", (event) => {
      if (dirty && !leaving) event.preventDefault();
    });
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-confirm]");
    if (button && !window.confirm(button.dataset.confirm)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  });
})();
