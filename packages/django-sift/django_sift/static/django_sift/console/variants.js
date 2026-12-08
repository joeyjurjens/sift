// A field's "Add a way to match": typing a search shows which of the field's
// values each recipe would find, and the settings that only some recipes
// have (how a keyword recipe cleans values, whether text searches read
// it) show for those recipes. Without JavaScript every setting shows and
// the try-out box stays hidden.
//
// Cleaning switches (on a variant being added, or an added keyword field)
// show what they make of the field's values as they change, and of what a
// visitor types.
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

  window.sift.start("form.sift-variant-add", (form) => {
    const parts = [...form.querySelectorAll("[data-sift-recipe-part]")];
    const suffix = form.querySelector("[data-sift-variant-suffix]");
    const update = () => {
      const chosen = form.querySelector("input[name=recipe]:checked");
      if (suffix && chosen) suffix.textContent = chosen.dataset.suffix;
      for (const part of parts) {
        const wanted = part.dataset.siftRecipePart;
        part.hidden = !chosen || (chosen.value !== wanted && chosen.dataset.type !== wanted);
      }
    };
    form.addEventListener("change", (event) => {
      if (event.target.name === "recipe") update();
    });
    update();
  });

  window.sift.start("[data-sift-cleaning]", (box) => {
    const form = box.closest("form");
    const target = box.querySelector("[data-sift-cleaning-rows]");
    const input = box.querySelector("[data-sift-cleaning-try]");
    if (!form || !target) return;
    input.hidden = false;
    const refresh = () =>
      window.sift.fragment(target, box.dataset.url, () => {
        const body = new FormData(form);
        body.set("prefix", box.dataset.prefix);
        body.set("try", input.value);
        return body;
      });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
    });
    box.addEventListener("input", refresh);
    box.addEventListener("change", refresh);
  });
})();
