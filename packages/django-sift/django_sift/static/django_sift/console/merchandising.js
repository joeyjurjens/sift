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
    const editable = Boolean(template);

    if (editable) {
      // Only the lists show; a stylesheet's display would beat `hidden`.
      for (const wrap of form.querySelectorAll("[data-sift-ids]")) wrap.style.display = "none";
      for (const actions of form.querySelectorAll("[data-sift-item-actions]")) actions.hidden = false;
      finder.hidden = false;
      for (const item of lists.pinned.querySelectorAll(":scope > li")) item.draggable = true;

      // Pins in order by dragging; the arrows do the same from the keyboard.
      let dragged = null;
      lists.pinned.addEventListener("dragstart", (event) => {
        dragged = event.target.closest?.("li[data-id]");
        if (!dragged) return;
        event.dataTransfer.effectAllowed = "move";
        dragged.classList.add("sift-dragging");
      });
      lists.pinned.addEventListener("dragover", (event) => {
        if (!dragged) return;
        event.preventDefault();
        const over = event.target.closest("li[data-id]");
        if (!over || over === dragged) return;
        const after = event.clientY > over.getBoundingClientRect().top + over.offsetHeight / 2;
        if (after) over.after(dragged);
        else over.before(dragged);
      });
      lists.pinned.addEventListener("dragend", () => {
        if (!dragged) return;
        dragged.classList.remove("sift-dragging");
        dragged = null;
        sync();
      });
    }

    let timer = null;
    let controller = null;
    const refresh = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        preview.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(page.dataset.previewUrl, {
            method: "POST",
            body: new FormData(form),
            signal: controller.signal,
          });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          preview.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") preview.textContent = `The preview failed: ${error.message}`;
        } finally {
          preview.setAttribute("aria-busy", "false");
        }
      }, 300);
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

    const add = (kind, id, title) => {
      // A document is pinned or hidden, never both.
      for (const list of Object.values(lists)) list.querySelector(`li[data-id="${CSS.escape(id)}"]`)?.remove();
      const item = template.content.firstElementChild.cloneNode(true);
      item.dataset.id = id;
      item.querySelector("[data-sift-title]").textContent = title || id;
      item.querySelector("[data-sift-id]").textContent = id;
      item.querySelector("[data-sift-item-actions]").hidden = false;
      if (kind === "hidden") for (const button of item.querySelectorAll("[data-sift-move]")) button.remove();
      item.draggable = kind === "pinned";
      if (kind === "pinned") lists.pinned.append(item);
      else lists.hidden.append(item);
      sync();
    };

    page.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button || !page.contains(button)) return;
      if (button.dataset.siftAdd) {
        const found = button.closest("li[data-id]");
        add(button.dataset.siftAdd, found.dataset.id, found.dataset.title);
        button.closest(".sift-row-actions").replaceChildren(
          Object.assign(document.createElement("span"), {
            className: "sift-sub",
            textContent: button.dataset.siftAdd === "pinned" ? "Pinned" : "Hidden",
          }),
        );
      } else if (button.dataset.siftMove) {
        const item = button.closest("li");
        const sibling = button.dataset.siftMove === "-1" ? item.previousElementSibling : item.nextElementSibling;
        if (!sibling) return;
        if (button.dataset.siftMove === "-1") sibling.before(item);
        else sibling.after(item);
        button.focus();
        sync();
      } else if (button.hasAttribute("data-sift-remove")) {
        button.closest("li").remove();
        sync();
      }
    });

    // Finding documents: as you type, from the index, curations left out.
    if (finder) {
      const input = finder.querySelector("input[type=search]");
      const found = finder.querySelector("[data-sift-found]");
      let findTimer = null;
      let finding = null;
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") event.preventDefault();
      });
      input.addEventListener("input", () => {
        clearTimeout(findTimer);
        findTimer = setTimeout(async () => {
          finding?.abort();
          finding = new AbortController();
          const url = new URL(page.dataset.findUrl, location.href);
          url.searchParams.set("q", input.value.trim());
          try {
            const response = await fetch(url, { signal: finding.signal });
            if (response.ok) found.innerHTML = await response.text();
          } catch (error) {
            if (error.name !== "AbortError") found.textContent = error.message;
          }
        }, 250);
      });
    }

    form.addEventListener("change", refresh);
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=text], textarea")) refresh();
    });
  });
})();
