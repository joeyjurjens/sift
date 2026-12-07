// A search profile's page: some text tried on the right shows its results
// as saved and with the changes, side by side, from the first moment (the
// box starts with a sample search) and as the fields change. Rows are added
// by the console's "Add a field" button.
(() => {
  "use strict";

  window.sift.start("[data-sift-profile]", (page) => {
    const form = page.querySelector("form[data-sift-dirty]");
    const input = page.querySelector("[data-sift-try]");
    const preview = page.querySelector("[data-sift-profile-preview]");

    const refresh = (delay = 300) =>
      window.sift.fragment(
        preview,
        page.dataset.previewUrl,
        () => {
          const body = new FormData(form);
          body.set("try", input.value);
          return body;
        },
        { delay },
      );
    input.addEventListener("input", () => refresh());
    form.addEventListener("change", () => refresh());
    form.addEventListener("input", () => refresh());
    refresh(0);
  });
})();
