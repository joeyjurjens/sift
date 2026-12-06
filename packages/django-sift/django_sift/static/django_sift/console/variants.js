// A field's "Add a variant": typing a search shows which of the field's
// values each recipe would find. Without JavaScript the box stays hidden.
(() => {
  "use strict";

  window.sift.start("[data-sift-variant-previews]", (box) => {
    const input = box.querySelector("[data-sift-variant-try]");
    const target = box.querySelector("[data-sift-variant-rows]");
    const token = box.closest("form")?.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    input.hidden = false;
    let timer = null;
    let controller = null;
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
    });
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        const body = new FormData();
        body.set("csrfmiddlewaretoken", token);
        body.set("q", input.value);
        target.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(box.dataset.url, { method: "POST", body, signal: controller.signal });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          target.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") target.textContent = `The preview failed: ${error.message}`;
        } finally {
          target.setAttribute("aria-busy", "false");
        }
      }, 300);
    });
  });
})();
