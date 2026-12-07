// A curation's page: documents found by searching are pinned or hidden in
// place, pinned ones are dragged or moved up and down, and the preview follows every change
// before it's saved. The lists write the id fields the form saves; without
// JavaScript those fields are edited directly.
(() => {
  "use strict";

  window.sift.start("[data-sift-curation]", (page) => {
    const form = page.querySelector("form[data-sift-dirty]");
    const preview = page.querySelector("[data-sift-curation-preview]");
    const finder = page.querySelector("[data-sift-finder]");
    const template = page.querySelector("template[data-sift-item]");
    const lists = {
      pinned: page.querySelector("[data-sift-list=pinned]"),
      hidden: page.querySelector("[data-sift-list=hidden]"),
    };
    const fields = {
      pinned: form.querySelector("[name=pinned]"),
      hidden: form.querySelector("[name=hidden]"),
    };

    // The id fields follow the lists, and the form knows it changed.
    const sync = () => {
      for (const [kind, list] of Object.entries(lists)) {
        const ids = [...list.querySelectorAll(":scope > li[data-id]")].map((item) => item.dataset.id);
        fields[kind].value = ids.join("\n");
        page.querySelector(`[data-sift-none=${kind}]`).hidden = ids.length > 0;
      }
      fields.pinned.dispatchEvent(new Event("change", { bubbles: true }));
    };

    if (template) {
      // Only the lists show.
      for (const wrap of form.querySelectorAll("[data-sift-ids]")) wrap.hidden = true;
      for (const actions of form.querySelectorAll("[data-sift-item-actions]")) actions.hidden = false;
      finder.hidden = false;
      for (const item of lists.pinned.querySelectorAll(":scope > li")) item.draggable = true;
      window.sift.reorderable(lists.pinned, "li[data-id]", sync);
    }

    const add = (kind, id, title) => {
      // A document is pinned or hidden, never both.
      for (const list of Object.values(lists)) list.querySelector(`li[data-id="${CSS.escape(id)}"]`)?.remove();
      const item = template.content.firstElementChild.cloneNode(true);
      item.dataset.id = id;
      item.querySelector("[data-sift-title]").textContent = title || id;
      item.querySelector("[data-sift-id]").textContent = id;
      item.querySelector(".sift-doc-title").title = `id ${id}`;
      item.querySelector("[data-sift-item-actions]").hidden = false;
      if (kind === "hidden") for (const button of item.querySelectorAll("[data-sift-move]")) button.remove();
      item.draggable = kind === "pinned";
      lists[kind].append(item);
      sync();
    };

    page.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button || !page.contains(button)) return;
      if (button.dataset.siftAdd) {
        const found = button.closest("li[data-id]");
        add(button.dataset.siftAdd, found.dataset.id, found.dataset.title);
        button.closest(".sift-row-actions").replaceChildren(
          window.sift.element("span", {
            className: "sift-sub",
            textContent: button.dataset.siftAdd === "pinned" ? "Pinned" : "Hidden",
          }),
        );
      } else if (button.hasAttribute("data-sift-remove")) {
        button.closest("li").remove();
        sync();
      }
    });

    // Finding documents: as you type, from the index, curations left out.
    if (finder) {
      const input = finder.querySelector("input[type=search]");
      const found = finder.querySelector("[data-sift-found]");
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") event.preventDefault();
      });
      input.addEventListener("input", () => {
        const url = new URL(page.dataset.findUrl, location.href);
        url.searchParams.set("q", input.value.trim());
        window.sift.fragment(found, url, null, { delay: 250 });
      });
    }

    // The value box means something once a field is picked.
    const whenField = form.querySelector("select[name=when_field]");
    const whenValue = form.querySelector("[name=when_value]");
    if (whenField && whenValue) {
      const follow = () => {
        whenValue.hidden = !whenField.value && !whenValue.value;
      };
      whenField.addEventListener("change", follow);
      follow();
    }

    const refresh = () => window.sift.fragment(preview, page.dataset.previewUrl, () => new FormData(form));
    form.addEventListener("change", refresh);
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=text], textarea")) refresh();
    });
  });
})();
