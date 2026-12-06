// A field's "How values look": the facet's preview follows the sources and
// the values set by hand as they change, before saving.
(() => {
  "use strict";

  window.sift.start("[data-sift-looks]", (card) => {
    const form = card.closest("form");
    const target = card.querySelector("[data-sift-looks-preview]");
    if (!form || !target) return;
    let timer = null;
    let controller = null;
    const refresh = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        target.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(card.dataset.previewUrl, {
            method: "POST",
            body: new FormData(form),
            signal: controller.signal,
          });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          target.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") target.textContent = `The preview failed: ${error.message}`;
        } finally {
          target.setAttribute("aria-busy", "false");
        }
      }, 350);
    };
    card.addEventListener("input", refresh);
    card.addEventListener("change", refresh);
  });
})();
