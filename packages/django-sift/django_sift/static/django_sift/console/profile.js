// A search profile's page: rows of fields are added in place, and some text
// tried on the right shows its results as saved and with the changes, side
// by side. Without JavaScript, the page saves one new row at a time.
(() => {
  "use strict";

  window.sift.start("[data-sift-profile]", (page) => {
    const form = page.querySelector("form[data-sift-dirty]");
    const rows = form.querySelector("[data-sift-entries]");
    const template = form.querySelector("template[data-sift-entry-template]");
    const total = form.querySelector("[name=entries-TOTAL_FORMS]");
    const add = form.querySelector("[data-sift-add-entry]");
    const input = page.querySelector("[data-sift-try]");
    const preview = page.querySelector("[data-sift-profile-preview]");

    if (add && template) {
      add.hidden = false;
      add.addEventListener("click", () => {
        const index = Number(total.value);
        const row = document.createElement("tbody");
        row.innerHTML = template.innerHTML.replaceAll("__prefix__", String(index));
        rows.append(...row.children);
        total.value = String(index + 1);
        rows.lastElementChild.querySelector("select")?.focus();
      });
    }

    let timer = null;
    let controller = null;
    const refresh = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        const body = new FormData(form);
        body.set("try", input.value);
        try {
          const response = await fetch(page.dataset.previewUrl, { method: "POST", body, signal: controller.signal });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          preview.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") preview.textContent = `The comparison failed: ${error.message}`;
        }
      }, 300);
    };
    input.addEventListener("input", refresh);
    form.addEventListener("change", refresh);
    form.addEventListener("input", refresh);
  });
})();
