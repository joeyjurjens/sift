// A field's "Add a variant": typing a search shows which of the field's
// values each recipe would find. Without JavaScript the box stays hidden.
(() => {
  "use strict";

  window.sift.start("[data-sift-variant-previews]", (box) => {
    const input = box.querySelector("[data-sift-variant-try]");
    const target = box.querySelector("[data-sift-variant-rows]");
    const token = box.closest("form")?.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
    input.hidden = false;
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
    });
    input.addEventListener("input", () => {
      window.sift.fragment(target, box.dataset.url, () => {
        const body = new FormData();
        body.set("csrfmiddlewaretoken", token);
        body.set("q", input.value);
        return body;
      });
    });
  });
})();
