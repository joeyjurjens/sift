// Analyzers: the list page tries chosen analyzers as text is typed; an
// analyzer's page edits its steps (added, moved, removed, each showing only
// the options its kind takes) and tries the unsaved steps as they change.
// Without JavaScript, both pages still work as plain forms.
(() => {
  "use strict";

  const MAX_COMPARED = 3;

  // Posts `body` to `url` and puts the fragment in `target`, one at a time.
  const trier = (url, target) => {
    let timer = null;
    let controller = null;
    return (body) => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        controller?.abort();
        controller = new AbortController();
        target.setAttribute("aria-busy", "true");
        try {
          const response = await fetch(url, { method: "POST", body: body(), signal: controller.signal });
          if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
          target.innerHTML = await response.text();
        } catch (error) {
          if (error.name !== "AbortError") target.textContent = `The try-out failed: ${error.message}`;
        } finally {
          target.setAttribute("aria-busy", "false");
        }
      }, 300);
    };
  };

  window.sift.start("[data-sift-analyzer-try]", (card) => {
    const form = card.querySelector("[data-sift-try-form]");
    const run = trier(card.dataset.tryUrl, card.querySelector("[data-sift-trials]"));
    const boxes = [...form.querySelectorAll("input[name=analyzer]")];
    // At most three side by side: the others wait until one is unticked.
    const limit = () => {
      const full = boxes.filter((box) => box.checked).length >= MAX_COMPARED;
      for (const box of boxes) box.disabled = full && !box.checked;
    };
    limit();
    const changed = () => {
      limit();
      // The address keeps the try-out, so it can be shared or reloaded.
      const params = new URLSearchParams(new FormData(form));
      params.delete("csrfmiddlewaretoken");
      history.replaceState(history.state, "", `?${params}`);
      run(() => new FormData(form));
    };
    form.addEventListener("input", changed);
    form.addEventListener("change", changed);
  });

  window.sift.start("[data-sift-analyzer-editor]", (page) => {
    const form = page.querySelector("form[data-sift-dirty]");
    const list = page.querySelector("[data-sift-steps]");
    const count = page.querySelector("[data-sift-steps-count]");
    const template = page.querySelector("template[data-sift-step-template]");
    const add = page.querySelector("[data-sift-add-step]");
    const inputs = page.querySelector("[data-sift-try-inputs]");
    const options = JSON.parse(page.querySelector("#sift-step-options")?.textContent || "{}");
    const run = trier(page.dataset.tryUrl, page.querySelector("[data-sift-trials]"));
    const editable = Boolean(add);

    // Only the options the step's kind takes show.
    const showOptions = (row) => {
      const kind = row.querySelector("select[name$='-kind']")?.value || "";
      const wanted = new Set(options[kind] || []);
      for (const option of row.querySelectorAll("[data-sift-option]")) {
        option.hidden = !wanted.has(option.dataset.siftOption);
      }
    };

    // Fields are numbered in page order, which is the order steps run in.
    const renumber = () => {
      const rows = [...list.querySelectorAll(":scope > [data-sift-step]")];
      rows.forEach((row, number) => {
        for (const element of row.querySelectorAll("[name], [id], label[for]")) {
          for (const attribute of ["name", "id", "for"]) {
            const value = element.getAttribute(attribute);
            if (value) element.setAttribute(attribute, value.replace(/step-(\d+|__n__)-/, `step-${number}-`));
          }
        }
      });
      count.value = String(rows.length);
    };

    const body = () => {
      const data = new FormData(form);
      data.set("draft", "1");
      for (const input of inputs.querySelectorAll("input, select")) data.set(input.name, input.value);
      return data;
    };
    const changed = () => {
      form.dispatchEvent(new Event("change"));
      run(body);
    };

    for (const row of list.querySelectorAll("[data-sift-step]")) showOptions(row);
    if (editable) {
      add.hidden = false;
      for (const move of list.querySelectorAll("[data-sift-step-move]")) move.hidden = false;
      add.addEventListener("click", () => {
        const row = template.content.firstElementChild.cloneNode(true);
        row.querySelector("[data-sift-step-move]").hidden = false;
        list.append(row);
        renumber();
        showOptions(row);
        row.querySelector("select")?.focus();
      });
      list.addEventListener("click", (event) => {
        const button = event.target.closest("[data-sift-move]");
        if (!button) return;
        const row = button.closest("[data-sift-step]");
        const sibling = button.dataset.siftMove === "-1" ? row.previousElementSibling : row.nextElementSibling;
        if (!sibling) return;
        if (button.dataset.siftMove === "-1") sibling.before(row);
        else sibling.after(row);
        renumber();
        button.focus();
        changed();
      });
    }
    form.addEventListener("change", (event) => {
      const row = event.target.closest?.("[data-sift-step]");
      if (row) showOptions(row);
      if (event.isTrusted) run(body);
    });
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[type=number], input[type=text]")) run(body);
    });
    inputs.addEventListener("input", () => run(body));
    inputs.addEventListener("change", () => run(body));
  });
})();
