// The search pages builder: entries move by dragging or with their arrows,
// a widget shows its own options, and the preview follows every change
// before it's saved. Without JavaScript the page still saves: positions are
// numbers, every widget's options show.
(() => {
  "use strict";

  window.sift.start("[data-sift-builder]", (form) => {
    const list = form.querySelector("[data-sift-entries]");
    const preview = form.querySelector("[data-sift-builder-preview]");
    const canEdit = form.dataset.canEdit === "true";
    const entries = () => [...list.querySelectorAll(":scope > [data-sift-entry]")];

    // Positions follow the list's order; the number inputs are for pages
    // without JavaScript.
    const number = () => {
      entries().forEach((entry, index) => {
        const position = entry.querySelector("input[name$='-position']");
        if (position) position.value = String((index + 1) * 10);
      });
    };
    for (const field of form.querySelectorAll("[data-sift-position]")) field.hidden = true;

    let refresh = () => {};
    const moved = () => {
      number();
      form.dispatchEvent(new Event("change", { bubbles: true }));
      refresh();
    };

    if (canEdit) {
      for (const arrows of form.querySelectorAll(".sift-entry-move:not([data-locked])")) arrows.hidden = false;
      list.addEventListener("click", (event) => {
        const button = event.target.closest("[data-sift-move]");
        if (!button) return;
        const entry = button.closest("[data-sift-entry]");
        const sibling = button.dataset.siftMove === "-1" ? entry.previousElementSibling : entry.nextElementSibling;
        if (!sibling) return;
        if (button.dataset.siftMove === "-1") sibling.before(entry);
        else sibling.after(entry);
        button.focus();
        moved();
      });

      let dragged = null;
      list.addEventListener("dragstart", (event) => {
        dragged = event.target.closest?.("[data-sift-entry][draggable=true]");
        if (!dragged) return;
        event.dataTransfer.effectAllowed = "move";
        dragged.classList.add("sift-dragging");
      });
      list.addEventListener("dragover", (event) => {
        if (!dragged) return;
        event.preventDefault();
        const over = event.target.closest("[data-sift-entry]");
        if (!over || over === dragged) return;
        const after = event.clientY > over.getBoundingClientRect().top + over.offsetHeight / 2;
        if (after) over.after(dragged);
        else over.before(dragged);
      });
      list.addEventListener("dragend", () => {
        if (!dragged) return;
        dragged.classList.remove("sift-dragging");
        dragged = null;
        moved();
      });
    }

    // Only the chosen widget's options show; "Default" shows the default's.
    const showOptions = (entry) => {
      const chosen = entry.querySelector("input[type=radio][name$='-widget']:checked");
      if (!chosen) return;
      for (const options of entry.querySelectorAll("[data-sift-widget-options]")) {
        options.hidden = chosen.value
          ? options.dataset.siftWidgetOptions !== chosen.value
          : options.dataset.default !== "true";
      }
    };
    for (const entry of entries()) showOptions(entry);

    // The preview, from the fields as they stand.
    let controller = null;
    let timer = null;
    refresh = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        number();
        preview.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(form.dataset.previewUrl, {
            method: "POST",
            body: new FormData(form),
            signal: controller.signal,
            headers: { Accept: "text/html" },
          });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          preview.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") preview.textContent = `The preview failed: ${error.message}`;
        } finally {
          preview.setAttribute("aria-busy", "false");
        }
      }, 350);
    };

    form.addEventListener("change", (event) => {
      const entry = event.target.closest?.("[data-sift-entry]");
      if (entry && event.target.matches("input[type=radio][name$='-widget']")) showOptions(entry);
      if (event.isTrusted || event.target !== form) refresh();
    });
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=text], input[type=number]")) refresh();
    });
    form.addEventListener("submit", number);
  });
})();
