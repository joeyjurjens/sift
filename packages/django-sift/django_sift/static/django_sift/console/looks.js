// A field's "How values look": the facet's preview follows the sources and
// the values set by hand as they change, before saving.
(() => {
  "use strict";

  window.sift.start("[data-sift-looks]", (card) => {
    const form = card.closest("form");
    const target = card.querySelector("[data-sift-looks-preview]");
    if (!form || !target) return;
    const refresh = () =>
      window.sift.fragment(target, card.dataset.previewUrl, () => new FormData(form), { delay: 350 });
    card.addEventListener("input", refresh);
    card.addEventListener("change", refresh);
  });
})();
