// The Fields tab's value-group editor: raw values ("navy", "marine blue")
// shown to visitors as one facet value ("Blue"). It keeps each keyword
// field's hidden "groups" input in step; the server does the matching, so
// the preview is what the index will hold.
(() => {
  "use strict";

  const table = document.querySelector("table.sift-fields[data-groups-url]");
  if (!table) return;
  const url = table.dataset.groupsUrl;
  const canEdit = table.dataset.canEdit === "true";
  const numbers = new Intl.NumberFormat();
  const NEW_GROUP = "\u0000new";

  const element = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    for (const child of children) {
      if (child != null) node.append(child);
    }
    return node;
  };
  const same = (a, b) => a.trim().toLowerCase().replace(/\s+/g, " ") === b.trim().toLowerCase().replace(/\s+/g, " ");
  const titled = (text) => text.charAt(0).toUpperCase() + text.slice(1);

  const swatchDot = (colour) =>
    element("span", {
      className: `sift-vg-dot${colour ? "" : " sift-vg-dot-none"}`,
      style: colour ? `--sift-swatch: ${colour}` : "",
      ariaHidden: "true",
    });

  class GroupEditor {
    constructor(toggle) {
      this.toggle = toggle;
      this.field = toggle.dataset.field;
      this.input = toggle.previousElementSibling;
      this.row = document.getElementById(`sift-groups-${this.field}`);
      this.groups = this.read();
      this.result = null;
      this.built = false;
      this.timer = null;
      this.request = 0;
      this.filter = "";
      this.onlyUngrouped = false;
      this.summarize();
      toggle.addEventListener("click", () => this.open(this.row.hidden));
    }

    read() {
      try {
        const value = JSON.parse(this.input.value || "[]");
        return Array.isArray(value)
          ? value.map((group) => ({ label: "", values: [], contains: [], swatch: "", ...group }))
          : [];
      } catch {
        return [];
      }
    }

    saved() {
      return this.groups
        .filter((group) => group.label.trim())
        .map((group) => ({
          label: group.label.trim(),
          values: [...new Set(group.values.map((v) => v.trim()).filter(Boolean))],
          contains: [...new Set(group.contains.map((w) => w.trim()).filter(Boolean))],
          swatch: group.swatch || "",
        }));
    }

    summarize() {
      const labels = this.saved().map((group) => group.label);
      this.toggle.replaceChildren();
      if (!labels.length) {
        this.toggle.textContent = canEdit ? "+ Group values" : "—";
      } else {
        for (const group of this.saved().slice(0, 4)) this.toggle.append(swatchDot(group.swatch));
        this.toggle.append(` ${labels.length} group${labels.length > 1 ? "s" : ""}`);
      }
      this.toggle.title = labels.length ? `Groups: ${labels.join(", ")}` : "Show several values as one, like navy and marine blue as Blue";
      this.toggle.classList.toggle("sift-has-values", labels.length > 0);
    }

    open(show) {
      this.row.hidden = !show;
      this.toggle.setAttribute("aria-expanded", String(show));
      if (show && !this.built) this.build();
      // The column sits far right in a wide table: bring the editor's start into view.
      if (show) {
        requestAnimationFrame(() => {
          this.row.scrollIntoView({ block: "nearest" });
          window.scrollTo({ left: 0, top: window.scrollY });
        });
      }
      if (show) this.refresh();
    }

    build() {
      this.built = true;
      const cell = this.row.firstElementChild;
      this.source = element("span", { className: "sift-be-stats" });
      cell.append(
        element(
          "div",
          { className: "sift-be-head" },
          element("strong", { textContent: `Value groups for ${this.field}` }),
          element("span", {
            className: "help",
            textContent:
              " Visitors see one checkbox per group: “navy” and “marine blue” as Blue. Values in no group stay as they are. A value goes to the group that lists it exactly, else to the first whose words it contains (“blue” catches “navy blue”, not “blueberry”).",
          }),
          this.source,
        ),
      );
      this.groupList = element("div", { className: "sift-vg-groups" });
      this.valueList = element("ul", { className: "sift-vg-values" });
      this.facetList = element("ul", { className: "sift-vg-facet" });
      this.status = element("p", { className: "sift-be-status", role: "status" });

      const left = element("section", { className: "sift-vg-panel" }, element("h3", { textContent: "Groups" }), this.groupList);
      if (canEdit) {
        const add = element("button", { type: "button", className: "button", textContent: "+ Add group" });
        add.addEventListener("click", () => {
          this.groups.push({ label: "", values: [], contains: [], swatch: "" });
          this.changed();
          this.groupList.lastElementChild?.querySelector(".sift-vg-label")?.focus();
        });
        const suggest = element("button", {
          type: "button",
          className: "button",
          textContent: "✨ Suggest groups",
          title: "Colour families with swatches when the values are colours; spelling variants (XL, xl, X-L) of one value",
        });
        suggest.addEventListener("click", () => this.suggest());
        const clear = element("button", { type: "button", className: "button", textContent: "Remove all" });
        clear.addEventListener("click", () => {
          this.groups = [];
          this.changed();
        });
        left.append(element("div", { className: "sift-be-actions" }, add, suggest, clear));
      }

      const search = element("input", { type: "search", placeholder: "Filter values…", className: "sift-vg-search" });
      search.addEventListener("input", () => {
        this.filter = search.value;
        this.renderValues();
      });
      const only = element("input", { type: "checkbox" });
      only.addEventListener("change", () => {
        this.onlyUngrouped = only.checked;
        this.renderValues();
      });
      const right = element(
        "section",
        { className: "sift-vg-panel" },
        element("h3", { textContent: "Values" }),
        element("div", { className: "sift-vg-tools" }, search, element("label", {}, only, " Only ungrouped")),
        this.valueList,
      );
      const facet = element(
        "section",
        { className: "sift-vg-panel" },
        element("h3", { textContent: "What visitors see" }),
        this.facetList,
      );
      cell.append(
        element("div", { className: "sift-vg-columns" }, left, right, facet),
        this.status,
        element("p", { className: "help", textContent: "Saved with the other fields when you click Save; a rebuild then groups the documents." }),
      );
      this.renderGroups();
    }

    // Counts per group, from the latest preview.
    groupStats(label) {
      const rows = (this.result?.values ?? []).filter((row) => row.group === label);
      return { values: rows.length, documents: rows.reduce((sum, row) => sum + row.count, 0) };
    }

    renderGroups() {
      this.groupList.replaceChildren(...this.groups.map((group, position) => this.renderGroup(group, position)));
      if (!this.groups.length) {
        this.groupList.append(
          element("p", {
            className: "help",
            textContent: canEdit ? "No groups yet. Add one, pick values on the right, or let the values suggest some." : "No groups.",
          }),
        );
      }
    }

    renderGroup(group, position) {
      const card = element("div", { className: "sift-vg-card" });
      const label = element("input", {
        type: "text",
        value: group.label,
        placeholder: "Group label, e.g. Blue",
        maxLength: 100,
        className: "sift-vg-label",
        disabled: !canEdit,
      });
      label.addEventListener("input", () => {
        group.label = label.value;
        this.changed({ rerender: false });
      });
      const colour = element("input", {
        type: "color",
        value: group.swatch || "#888888",
        title: "Swatch shown with the group, e.g. for colour filters",
        className: `sift-vg-colour${group.swatch ? "" : " sift-vg-colour-none"}`,
        disabled: !canEdit,
      });
      colour.addEventListener("input", () => {
        group.swatch = colour.value;
        colour.classList.remove("sift-vg-colour-none");
        this.changed({ rerender: false });
      });
      const stats = this.groupStats(group.label.trim());
      const header = element(
        "div",
        { className: "sift-vg-card-head" },
        colour,
        label,
        element("span", {
          className: "sift-vg-card-stats",
          textContent: this.result ? `${stats.values} value${stats.values === 1 ? "" : "s"} · ${numbers.format(stats.documents)}` : "",
          title: "Values in this group, and how many documents they have",
        }),
      );
      if (canEdit) {
        const icon = (text, title, act) => {
          const node = element("button", { type: "button", textContent: text, title, className: "sift-be-icon" });
          node.addEventListener("click", act);
          return node;
        };
        if (group.swatch) {
          header.append(icon("⊘", "No swatch", () => {
            group.swatch = "";
            this.changed();
          }));
        }
        header.append(
          icon("↑", "Earlier: wins over later groups", () => this.move(position, -1)),
          icon("↓", "Later", () => this.move(position, 1)),
          icon("×", "Remove this group", () => {
            this.groups.splice(position, 1);
            this.changed();
          }),
        );
      }
      card.append(
        header,
        this.chips(group, "values", "Values", "Add a value…"),
        this.chips(group, "contains", "Any value with the word", "Add a word…"),
      );
      return card;
    }

    chips(group, key, title, placeholder) {
      const box = element("div", { className: "sift-vg-chips" }, element("span", { className: "sift-vg-chips-title", textContent: `${title}:` }));
      for (const [index, item] of group[key].entries()) {
        const chip = element("span", { className: "sift-vg-chip" }, item);
        if (canEdit) {
          const remove = element("button", { type: "button", textContent: "×", title: `Remove “${item}”` });
          remove.addEventListener("click", () => {
            group[key].splice(index, 1);
            this.changed();
          });
          chip.append(remove);
        }
        box.append(chip);
      }
      if (canEdit) {
        const input = element("input", { type: "text", placeholder, className: "sift-vg-chip-input" });
        const commit = () => {
          for (const part of input.value.split(",")) {
            const text = part.trim();
            if (text && !group[key].some((existing) => same(existing, text))) group[key].push(text);
          }
          input.value = "";
          this.changed();
        };
        input.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === ",") {
            event.preventDefault(); // Enter would submit the whole form
            commit();
          }
        });
        input.addEventListener("blur", () => input.value.trim() && commit());
        box.append(input);
      }
      return box;
    }

    move(position, step) {
      const target = position + step;
      if (target < 0 || target >= this.groups.length) return;
      [this.groups[position], this.groups[target]] = [this.groups[target], this.groups[position]];
      this.changed();
    }

    addValue(value, choice) {
      if (choice === NEW_GROUP) {
        this.groups.push({ label: titled(value), values: [value], contains: [], swatch: "" });
      } else {
        const group = this.groups.find((candidate) => candidate.label.trim() === choice);
        if (group && !group.values.some((existing) => same(existing, value))) group.values.push(value);
      }
      this.changed();
    }

    renderValues() {
      if (!this.result) return;
      const wanted = this.filter.trim().toLowerCase();
      const rows = this.result.values.filter(
        (row) => (!this.onlyUngrouped || !row.group) && (!wanted || row.value.toLowerCase().includes(wanted)),
      );
      const swatches = Object.fromEntries(this.saved().map((group) => [group.label, group.swatch]));
      const labels = this.saved().map((group) => group.label);
      this.valueList.replaceChildren(
        ...rows.slice(0, 300).map((row) => {
          const item = element(
            "li",
            { className: row.group ? "" : "sift-vg-ungrouped" },
            element("span", { className: "sift-vg-value", textContent: row.value }),
            element("span", { className: "sift-vg-count", textContent: numbers.format(row.count) }),
          );
          if (row.group) {
            item.append(element("span", { className: "sift-vg-pill" }, swatchDot(swatches[row.group]), ` ${row.group}`));
          } else if (canEdit) {
            const pick = element(
              "select",
              { className: "sift-vg-pick", title: `Put “${row.value}” in a group` },
              element("option", { value: "", textContent: "Add to…" }),
              ...labels.map((label) => element("option", { value: label, textContent: label })),
              element("option", { value: NEW_GROUP, textContent: "New group" }),
            );
            pick.addEventListener("change", () => pick.value && this.addValue(row.value, pick.value));
            item.append(pick);
          } else {
            item.append(element("span", { className: "sift-vg-pill sift-vg-pill-none", textContent: "no group" }));
          }
          return item;
        }),
      );
      if (rows.length > 300) {
        this.valueList.append(element("li", { className: "help", textContent: `…and ${rows.length - 300} more: filter to find them.` }));
      }
      if (!rows.length) {
        this.valueList.append(element("li", { className: "help", textContent: this.result.values.length ? "No values match." : "No document has a value yet." }));
      }
    }

    renderFacet() {
      if (!this.result) return;
      const approx = this.result.exact ? "" : "≈ ";
      this.facetList.replaceChildren(
        ...this.result.facet.slice(0, 40).map((entry) =>
          element(
            "li",
            { className: entry.group ? "sift-vg-is-group" : "" },
            swatchDot(entry.swatch),
            element("span", { textContent: ` ${entry.label}` }),
            element("span", { className: "sift-vg-count", textContent: ` ${approx}${numbers.format(entry.count)}` }),
            entry.group
              ? element("span", { className: "help", textContent: ` ${entry.values} value${entry.values === 1 ? "" : "s"}` })
              : null,
          ),
        ),
      );
      if (this.result.facet.length > 40) {
        this.facetList.append(element("li", { className: "help", textContent: `…${this.result.facet.length - 40} more` }));
      }
    }

    changed({ rerender = true } = {}) {
      this.input.value = JSON.stringify(this.saved());
      this.input.dispatchEvent(new Event("change", { bubbles: true }));
      this.summarize();
      if (rerender) this.renderGroups();
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.refresh(), 300);
    }

    async fetchJson(params) {
      const response = await fetch(`${url}?${new URLSearchParams({ field: this.field, ...params })}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
      if (!response.ok || data.error) throw new Error(data.error || `HTTP ${response.status}`);
      return data;
    }

    async refresh() {
      if (!this.built) return;
      const ticket = ++this.request; // only the latest answer is shown
      try {
        const data = await this.fetchJson({ groups: JSON.stringify(this.saved()) });
        if (ticket !== this.request) return;
        this.result = data;
        this.source.textContent =
          data.source === "index"
            ? ` ${numbers.format(data.values.length)} values, counted in the index.`
            : ` ${numbers.format(data.values.length)} values, read from the documents (the field isn't a facet, so this is a sample).`;
        const focused = this.groupList.contains(document.activeElement);
        if (!focused) this.renderGroups(); // counts on the cards; never under someone's cursor
        this.renderValues();
        this.renderFacet();
        this.status.className = "sift-be-status";
        if (!this.saved().length) {
          this.status.textContent = "";
        } else if (data.ungrouped) {
          this.status.classList.add("sift-be-info");
          this.status.textContent = `${numbers.format(data.ungrouped)} value${data.ungrouped === 1 ? "" : "s"} in no group: shown as they are.`;
        } else {
          this.status.classList.add("sift-be-ok");
          this.status.textContent = "✓ Every value is in a group.";
        }
      } catch (error) {
        if (ticket !== this.request) return;
        this.status.className = "sift-be-status sift-be-error";
        this.status.textContent = error.message;
      }
    }

    async suggest() {
      if (this.saved().length && !confirm("Replace the current groups with suggestions?")) return;
      this.status.className = "sift-be-status";
      this.status.textContent = "Looking at the values…";
      try {
        const data = await this.fetchJson({ suggest: "1" });
        if (!data.groups.length) {
          this.status.textContent = "Nothing to suggest: no colours, and no spelling variants of one value.";
          return;
        }
        this.groups = data.groups.map((group) => ({ label: "", values: [], contains: [], swatch: "", ...group }));
        this.changed();
      } catch (error) {
        this.status.className = "sift-be-status sift-be-error";
        this.status.textContent = error.message;
      }
    }
  }

  const editors = [...table.querySelectorAll(".sift-groups-toggle")].map((toggle) => new GroupEditor(toggle));
  for (const editor of editors) {
    if (editor.toggle.closest("tr")?.querySelector(".errornote")) editor.open(true);
  }
})();
