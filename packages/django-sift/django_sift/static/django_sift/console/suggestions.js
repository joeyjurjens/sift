// A search page's suggestions: lines move by dragging or with their
// arrows, each shows only the options of how it's shown, and the preview
// follows every change before it's saved, and what's typed in it. Without
// JavaScript the page still saves: positions are numbers, every option shows.
(() => {
  "use strict";

  window.sift.start("[data-sift-suggest]", (page) => {
    const form = page.querySelector("form[data-sift-dirty]");
    const list = form.querySelector("[data-sift-entries]");
    const template = form.querySelector("template[data-sift-line-template]");
    const add = form.querySelector("[data-sift-add-line]");
    const none = form.querySelector("[data-sift-none]");
    const total = form.querySelector("[name$=-TOTAL_FORMS]");
    const typed = page.querySelector("#sift-suggest-typed");
    const preview = page.querySelector("[data-sift-suggest-preview]");
    const numbers = new Set((form.dataset.numbers || "").split(" ").filter(Boolean));
    const lines = () => [...list.querySelectorAll(":scope > [data-sift-line]")];

    // Positions follow the list's order.
    const number = () => {
      lines().forEach((line, index) => {
        const position = line.querySelector("input[name$='-position']");
        if (position) position.value = String(index + 1);
      });
    };

    // Each line shows the options of how it's shown; a price needs a number.
    const showOptions = (line) => {
      const field = line.querySelector("select[name$='-field']");
      const show = line.querySelector("select[name$='-show']");
      if (!field || !show) return;
      const price = show.querySelector("option[value=price]");
      if (price) price.disabled = !numbers.has(field.value);
      if (price?.disabled && show.value === "price") show.value = "text";
      for (const option of line.querySelectorAll("[data-sift-line-option]")) {
        option.hidden = !option.dataset.siftLineOption.split(" ").includes(show.value);
      }
    };

    for (const line of lines()) {
      for (const position of line.querySelectorAll("[data-sift-position]")) position.hidden = true;
      showOptions(line);
    }

    const refresh = () =>
      window.sift.fragment(preview, page.dataset.previewUrl, () => {
        number();
        const data = new FormData(form);
        data.set("sift_typed", typed.value);
        return data;
      }, { delay: 300 });

    if (add) {
      add.hidden = false;
      add.addEventListener("click", () => {
        const index = Number(total.value);
        const holder = document.createElement("ol");
        holder.innerHTML = template.innerHTML.replaceAll("__prefix__", String(index));
        const line = holder.firstElementChild;
        for (const position of line.querySelectorAll("[data-sift-position]")) position.hidden = true;
        list.append(line);
        total.value = String(index + 1);
        if (none) none.hidden = true;
        showOptions(line);
        number();
        line.querySelector("select")?.focus();
        form.dispatchEvent(new Event("change", { bubbles: true }));
      });
      window.sift.reorderable(list, "[data-sift-line]", () => {
        number();
        form.dispatchEvent(new Event("change", { bubbles: true }));
      });
    } else {
      for (const move of list.querySelectorAll("[data-sift-move]")) move.hidden = true;
      for (const line of lines()) line.draggable = false;
    }

    form.addEventListener("change", (event) => {
      const line = event.target.closest?.("[data-sift-line]");
      if (line) showOptions(line);
      refresh();
    });
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=text], input[type=number]")) refresh();
    });
    typed.addEventListener("input", refresh);
  });
})();
