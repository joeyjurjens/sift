// A ranking rule's page. Each condition gets the controls that suit its
// field: real values to pick from, yes or no, a number, a date. They write
// the plain boxes the form saves, which are edited directly without
// JavaScript. The results without and with the rule follow every change
// before it's saved.
(() => {
  "use strict";

  const LISTED = 50;
  let ids = 0;

  // Picks values of `field` from the ones items have, as chips. A combobox:
  // typing narrows the list, arrows and Enter pick, Backspace takes the last
  // chip back. `single` keeps one. `words` holds the page's own texts.
  const valuePicker = ({ template, words, url, field, values, single = false, onChange }) => {
    const { element } = window.sift;
    const root = template.content.firstElementChild.cloneNode(true);
    const box = root.querySelector(".sift-tags");
    const input = root.querySelector("input");
    const list = root.querySelector("[role=listbox]");
    const status = root.querySelector("[role=status]");
    const placeholder = input.placeholder;
    let current = [...values];
    let common = null; // the most common values, and whether that's all of them
    let asking = null; // the request for them: a click focuses too, one will do
    let options = [];
    let active = -1;
    let controller = null;
    let timer;
    let failed = false;
    let shownFor = null; // the text the list is for
    let entered = false; // Enter was pressed before the list was there
    list.id = `sift-values-${++ids}`;
    input.setAttribute("aria-controls", list.id);

    const renderChips = () => {
      for (const chip of box.querySelectorAll(".sift-tag-chip")) chip.remove();
      for (const value of current) {
        const remove = element("button", { type: "button", textContent: "×" });
        remove.setAttribute("aria-label", `${words.remove} ${value}`);
        remove.addEventListener("click", () => {
          current = current.filter((each) => each !== value);
          changed();
          input.focus();
        });
        input.before(element("span", { className: "sift-tag-chip" }, element("span", { textContent: value }), remove));
      }
      input.placeholder = current.length ? "" : placeholder;
    };
    const changed = () => {
      renderChips();
      onChange([...current]);
    };

    const close = () => {
      list.hidden = true;
      options = [];
      active = -1;
      shownFor = null;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    };
    const highlight = (index) => {
      active = index;
      for (const [position, option] of options.entries()) {
        option.node.setAttribute("aria-selected", String(position === index));
      }
      if (index < 0) return input.removeAttribute("aria-activedescendant");
      input.setAttribute("aria-activedescendant", options[index].node.id);
      options[index].node.scrollIntoView({ block: "nearest" });
    };
    const pick = (value) => {
      if (single) current = [value];
      else if (!current.includes(value)) current.push(value);
      input.value = "";
      changed();
      if (single) close();
      else open();
    };

    const same = (a, b) => a.toLowerCase() === b.toLowerCase();
    const show = (found) => {
      const text = input.value.trim();
      shownFor = text;
      const left = found.filter(({ value }) => single || !current.includes(value)).slice(0, LISTED);
      list.replaceChildren();
      options = left.map(({ value, count }) => ({
        value,
        node: element(
          "li",
          {},
          element("span", { textContent: value }),
          element("span", { className: "sift-values-count", textContent: count }),
        ),
      }));
      status.textContent = "";
      if (text && !found.some(({ value }) => same(value, text))) {
        status.textContent = left.length ? "" : words.none;
        options.push({
          value: text,
          node: element(
            "li",
            { className: "sift-values-own" },
            element("span", { textContent: `“${text}”` }),
            element("span", { className: "sift-values-count", textContent: left.length ? words.use : `${words.none} ${words.use}` }),
          ),
        });
      }
      for (const [position, option] of options.entries()) {
        option.node.id = `${list.id}-${position}`;
        option.node.setAttribute("role", "option");
        option.node.setAttribute("aria-selected", "false");
        option.node.addEventListener("mousedown", (event) => {
          event.preventDefault(); // the box keeps the focus
          pick(option.value);
        });
        list.append(option.node);
      }
      active = -1;
      input.removeAttribute("aria-activedescendant");
      list.hidden = !options.length;
      input.setAttribute("aria-expanded", String(!list.hidden));
    };

    const choose = () => {
      entered = false;
      const typed = input.value.trim();
      const exact = options.find(({ value }) => same(value, typed));
      if (exact) pick(exact.value);
      else if (options.length) highlight(0);
    };

    const ask = async (text, signal) => {
      const target = new URL(url, location.href);
      target.searchParams.set("field", field);
      if (text) target.searchParams.set("q", text);
      const response = await fetch(target, { signal, headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(response.statusText);
      return response.json();
    };
    const open = async () => {
      const text = input.value.trim().toLowerCase();
      try {
        common ??= await (asking ??= ask(""));
        failed = false;
        if (document.activeElement !== input) return;
        const near = common.values.filter(({ value }) => value.toLowerCase().includes(text));
        show(near);
        if (common.complete || !text) {
          if (entered) choose();
          return;
        }
        controller?.abort();
        controller = new AbortController();
        const more = await ask(text, controller.signal);
        const listed = new Set(near.map(({ value }) => value));
        if (document.activeElement !== input) return;
        show([...near, ...more.values.filter(({ value }) => !listed.has(value))]);
        if (entered) choose();
      } catch (error) {
        if (error.name === "AbortError") return;
        failed = true;
        asking = null;
        close();
        input.placeholder = words.failed;
        status.textContent = words.failed;
        if (entered) {
          entered = false;
          pick(input.value.trim());
        }
      }
    };

    input.addEventListener("focus", open);
    input.addEventListener("click", () => {
      if (list.hidden) open();
    });
    input.addEventListener("input", (event) => {
      event.stopPropagation(); // only a picked value changes the rule
      entered = false;
      clearTimeout(timer);
      timer = setTimeout(open, common?.complete ? 0 : 200);
    });
    input.addEventListener("change", (event) => event.stopPropagation());
    input.addEventListener("blur", () => {
      entered = false;
      const typed = input.value.trim();
      const known = common?.values.find(({ value }) => same(value, typed));
      close();
      input.value = "";
      if (known && !current.includes(known.value)) {
        current = single ? [known.value] : [...current, known.value];
        changed();
      }
    });
    input.addEventListener("keydown", (event) => {
      const typed = input.value.trim();
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) open();
        else if (event.key === "ArrowDown") highlight((active + 1) % options.length);
        else highlight(active <= 0 ? options.length - 1 : active - 1);
      } else if (event.key === "Enter") {
        if (active >= 0) pick(options[active].value);
        else if (typed) {
          if (failed) pick(typed);
          else if (shownFor === typed) choose();
          else {
            entered = true;
            clearTimeout(timer);
            open();
          }
        }
        event.preventDefault();
      } else if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        close();
      } else if (event.key === "Backspace" && !input.value && current.length) {
        event.preventDefault();
        current.pop();
        changed();
      }
    });
    box.addEventListener("click", (event) => {
      if (event.target === box) input.focus();
    });
    renderChips();
    return root;
  };

  window.sift.start("[data-sift-ranking]", (page) => {
    const data = JSON.parse(page.dataset.siftRanking);
    const form = page.querySelector("form[data-sift-dirty]");
    const list = form.querySelector("[data-sift-entries]");
    const add = form.querySelector("[data-sift-add-condition]");
    const entry = form.querySelector("template[data-sift-entry-template]");
    const total = form.querySelector("[name$=-TOTAL_FORMS]");
    const words = page.querySelector("template[data-sift-words]").dataset;
    const control = (name) => page.querySelector(`template[data-sift-control="${name}"]`);
    const changed = (field) => field.dispatchEvent(new Event("change", { bubbles: true }));

    // The control for a field compared one way, by its template's name.
    const controlFor = (kind, op) => {
      if (op === "exists") return "";
      if (op === "between") return "between";
      if (kind === "date") return op === data.days ? "days" : "day";
      return kind;
    };

    const setUp = (row) => {
      const field = row.querySelector("select[name$='-field']");
      const op = row.querySelector("select[name$='-op']");
      const holder = row.querySelector("[data-sift-condition-value]");
      const plain = holder.querySelector("textarea");
      const plainLabel = holder.querySelector("label");
      let shown = null;
      plain.hidden = plainLabel.hidden = true;

      const fill = (name) => {
        for (const node of [...holder.children]) {
          if (node !== plain && node !== plainLabel) node.remove();
        }
        holder.hidden = !name;
        if (!name) return;
        const values = plain.value.split("\n").filter(Boolean);
        if (name === "choice") {
          holder.append(
            valuePicker({
              template: control("choice"),
              words,
              url: page.dataset.valuesUrl,
              field: field.value,
              values,
              onChange(next) {
                plain.value = next.join("\n");
                changed(plain);
              },
            }),
          );
          return;
        }
        holder.append(control(name).content.cloneNode(true));
        const boxes = [...holder.querySelectorAll("input, select")];
        for (const [index, each] of boxes.entries()) {
          if (values[index] !== undefined) each.value = values[index];
          const write = () => {
            plain.value = boxes.map((one) => one.value.trim()).join("\n");
          };
          each.addEventListener("input", write);
          each.addEventListener("change", write);
          write();
        }
      };

      const update = () => {
        const kind = data.fields[field.value];
        const ways = data.operators[kind] ?? [];
        const kept = ways.some(([value]) => value === op.value) ? op.value : ways[0]?.[0];
        op.replaceChildren(...ways.map(([value, label]) => new Option(label, value, false, value === kept)));
        op.hidden = !ways.length;
        const wanted = kind ? controlFor(kind, op.value) : "";
        const now = `${kind === "choice" ? field.value : ""}:${wanted}`;
        if (now === shown) return;
        // Another kind of value: what was typed for the last one doesn't fit.
        if (shown !== null) plain.value = "";
        shown = now;
        fill(wanted);
      };
      field.addEventListener("change", update);
      op.addEventListener("change", update);
      update();
    };

    // Removed rows stay in the form, ticked as deleted, out of sight.
    const rows = () => [...list.querySelectorAll(":scope > [data-sift-condition]:not([hidden])")];
    const arrange = () => {
      const seen = rows();
      for (const [index, row] of seen.entries()) {
        row.querySelector(".sift-condition-and").hidden = index === 0;
        const remove = row.querySelector(".sift-remove");
        if (remove) remove.hidden = seen.length === 1;
      }
      if (add) add.hidden = seen.length >= Number(page.dataset.max);
    };
    for (const row of rows()) setUp(row);
    arrange();

    add?.addEventListener("click", () => {
      const holder = document.createElement("ul");
      holder.innerHTML = entry.innerHTML.replaceAll("__prefix__", total.value);
      const row = holder.firstElementChild;
      list.append(row);
      total.value = String(Number(total.value) + 1);
      setUp(row);
      arrange();
      row.querySelector("select").focus();
    });
    list.addEventListener("change", (event) => {
      if (!event.target.matches("[name$='-DELETE']")) return;
      event.target.closest("[data-sift-condition]").hidden = true;
      arrange();
      rows().at(-1)?.querySelector("select").focus();
    });

    // One of the four choices, or an exact strength: the last one set.
    const effects = [...form.querySelectorAll("[name=effect]")];
    const exact = form.querySelector("[name=exact]");
    for (const effect of effects) {
      effect.addEventListener("change", () => {
        exact.value = "";
      });
    }
    exact.addEventListener("input", () => {
      if (exact.value.trim()) for (const effect of effects) effect.checked = false;
    });

    // Where it applies: the value is picked from the field's own.
    const whenField = form.querySelector("[name=when_field]");
    const whenValue = form.querySelector("[name=when_value]");
    const whenHolder = form.querySelector("[data-sift-when-value]");
    whenValue.hidden = true;
    const showWhen = () => {
      whenHolder.querySelector(".sift-values")?.remove();
      whenHolder.hidden = !whenField.value;
      if (!whenField.value) return;
      whenHolder.append(
        valuePicker({
          template: control("choice"),
          words,
          url: page.dataset.valuesUrl,
          field: whenField.value,
          values: whenValue.value ? [whenValue.value] : [],
          single: true,
          onChange([value = ""]) {
            whenValue.value = value;
            changed(whenValue);
          },
        }),
      );
    };
    whenField.addEventListener("change", () => {
      whenValue.value = "";
      showWhen();
    });
    showWhen();

    // How words match only matters once there are words, and the results
    // follow them until another search is tried.
    const query = form.querySelector("[name=query]");
    const match = form.querySelector("[data-sift-match]");
    const tried = page.querySelector("[data-sift-try]");
    let triedOwn = false;
    const followQuery = () => {
      match.hidden = !query.value.trim();
    };
    query.addEventListener("input", () => {
      followQuery();
      if (!triedOwn && query.value.trim()) tried.value = query.value;
    });
    followQuery();

    const preview = page.querySelector("[data-sift-ranking-preview]");
    const refresh = (delay = 300) =>
      window.sift.fragment(
        preview,
        page.dataset.previewUrl,
        () => {
          const body = new FormData(form);
          body.set("try", tried.value);
          return body;
        },
        { delay },
      );
    tried.addEventListener("input", () => {
      triedOwn = true;
      refresh();
    });
    form.addEventListener("input", () => refresh());
    form.addEventListener("change", () => refresh());
    refresh(0);
  });
})();
