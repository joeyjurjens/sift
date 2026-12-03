// The bucket editor: named ranges for number and date fields, with live
// counts from the engine. It keeps each entry's hidden "buckets" input in
// step, so the buckets are saved with the rest of the form. Each toggle
// sits in an entry (a table row, or a builder's [data-sift-entry]).
(() => {
  "use strict";

  // Started for each set of entries with buckets, whenever one appears.
  window.sift.start("[data-buckets-url]", (table) => {
  const url = table.dataset.bucketsUrl;
  const canEdit = table.dataset.canEdit === "true";
  const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

  const element = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    for (const child of children) {
      if (child != null) node.append(child);
    }
    return node;
  };

  const isDate = (type) => type === "date" || type === "datetime";
  const show = (type, value) =>
    isDate(type) ? String(value) : numbers.format(Number(value));

  // Mirrors the server's label_for(): "Under 50", "50 – 100", "4 & up".
  const autoLabel = (type, from, to) => {
    if (from == null && to == null) return "";
    if (from == null) return `Under ${show(type, to)}`;
    if (to == null) return `${show(type, from)} & up`;
    return `${show(type, from)} – ${show(type, to)}`;
  };

  const parseBound = (type, raw) => {
    const text = raw.trim();
    if (text === "") return null;
    if (isDate(type)) return text;
    const value = Number(text);
    return Number.isFinite(value) ? value : text; // the server says what's wrong
  };

  // Buckets that all leave the same end open nest inside each other.
  const thresholds = (buckets) =>
    buckets.length > 0 &&
    (buckets.every((bucket) => bucket.to == null) || buckets.every((bucket) => bucket.from == null));

  class Editor {
    constructor(toggle) {
      this.toggle = toggle;
      this.field = toggle.dataset.field;
      this.type = toggle.dataset.type.replace("[]", "");
      this.input = toggle.previousElementSibling;
      // The editor row: per form entry, which may differ from the index field's name.
      this.row = document.getElementById(toggle.getAttribute("aria-controls"));
      this.buckets = this.read();
      this.built = false;
      this.timer = null;
      this.request = 0;
      this.summarize();
      toggle.addEventListener("click", () => this.open(this.row.hidden));
    }

    entry() {
      return this.toggle.closest("tr, [data-sift-entry]") ?? this.toggle.parentElement;
    }

    read() {
      try {
        const value = JSON.parse(this.input.value || "[]");
        return Array.isArray(value) ? value : [];
      } catch {
        return [];
      }
    }

    // Whether the row's Facet setting is on: "Yes", or "Default (yes)".
    isFacet() {
      const select = this.entry().querySelector("select[name$='-facetable']");
      if (!select) return true;
      if (select.value) return select.value === "yes";
      return /\(yes\)/i.test(select.selectedOptions[0]?.textContent ?? "");
    }

    showFacetNote() {
      if (!this.facetNote) return;
      const off = !this.isFacet();
      this.facetNote.hidden = !off;
    }

    summarize() {
      const labels = this.buckets.map((bucket) => bucket.label).filter(Boolean);
      const text = labels.length ? labels.join(" · ") : canEdit ? "+ Add" : "—";
      this.toggle.textContent = text.length > 36 ? `${text.slice(0, 34)}…` : text;
      this.toggle.title = labels.length
        ? `${labels.length} bucket${labels.length > 1 ? "s" : ""}: ${labels.join(", ")}`
        : "Show named ranges as checkboxes with counts";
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
      if (show) this.preview();
    }

    build() {
      this.built = true;
      const cell = this.row.firstElementChild;
      this.stats = element("span", { className: "sift-be-stats" });
      this.status = element("p", { className: "sift-be-status", role: "status" });
      this.list = element("tbody");
      const head = element(
        "div",
        { className: "sift-be-head" },
        element("strong", { textContent: `Buckets for ${this.field}` }),
        element("span", {
          className: "help",
          textContent:
            " Shown on configured search pages as checkboxes with counts, instead of minimum and maximum inputs. “From” is included, “To” is not; leave either empty for an open end.",
        }),
        this.stats,
      );
      const columns = ["", "Label", "From", "To", "Documents", ""];
      const grid = element(
        "table",
        { className: "sift-be-grid" },
        element(
          "thead",
          {},
          element("tr", {}, ...columns.map((text) => element("th", { textContent: text }))),
        ),
        this.list,
      );
      this.facetNote = element(
        "p",
        { className: "sift-be-facet-note" },
        `Buckets count values, so ${this.field} has to be a facet. `,
      );
      if (canEdit) {
        const turnOn = element("button", { type: "button", className: "button", textContent: "Make it a facet" });
        turnOn.addEventListener("click", () => {
          const select = this.entry().querySelector("select[name$='-facetable']");
          select.value = "yes";
          select.dispatchEvent(new Event("change", { bubbles: true }));
          this.showFacetNote();
        });
        this.facetNote.append(turnOn, element("span", { className: "help", textContent: " Save to apply it; a rebuild then makes the counts exact on every engine." }));
      }
      this.entry().querySelector("select[name$='-facetable']")
        ?.addEventListener("change", () => this.showFacetNote());
      cell.append(head, this.facetNote, grid, this.status);
      this.showFacetNote();
      if (canEdit) {
        const add = element("button", { type: "button", className: "button", textContent: "+ Add bucket" });
        add.addEventListener("click", () => {
          this.buckets.push({ label: "", from: null, to: null });
          this.render();
          this.list.lastElementChild?.querySelector("input")?.focus();
        });
        const suggest = element("button", {
          type: "button",
          className: "button",
          textContent: "✨ Suggest from the data",
          title: "Ratings get “4★ & up”, dates get years, other numbers round bands without empty ones",
        });
        suggest.addEventListener("click", () => this.suggest());
        const clear = element("button", { type: "button", className: "button", textContent: "Remove all" });
        clear.addEventListener("click", () => {
          this.buckets = [];
          this.changed();
        });
        cell.append(
          element(
            "div",
            { className: "sift-be-actions" },
            add,
            suggest,
            clear,
            element("span", { className: "help", textContent: "Saved with the other fields when you click Save." }),
          ),
        );
      }
      this.render();
    }

    render() {
      this.list.replaceChildren(
        ...this.buckets.map((bucket, position) => this.renderRow(bucket, position)),
      );
      if (!this.buckets.length) {
        this.list.append(
          element(
            "tr",
            {},
            element("td", {
              colSpan: 6,
              className: "help",
              textContent: canEdit
                ? "No buckets: search pages show minimum and maximum inputs. Add one, or let the data suggest some."
                : "No buckets.",
            }),
          ),
        );
      }
    }

    renderRow(bucket, position) {
      const inputType = isDate(this.type) ? (this.type === "date" ? "date" : "text") : "number";
      const bound = (key, title) => {
        const input = element("input", {
          type: inputType,
          value: bucket[key] ?? "",
          title,
          disabled: !canEdit,
          className: "sift-be-bound",
        });
        if (inputType === "number") input.step = this.type === "integer" ? "1" : "any";
        input.addEventListener("input", () => {
          bucket[key] = parseBound(this.type, input.value);
          label.placeholder = autoLabel(this.type, bucket.from, bucket.to) || "Label";
          this.changed({ rerender: false });
        });
        return input;
      };
      const label = element("input", {
        type: "text",
        value: bucket.label ?? "",
        placeholder: autoLabel(this.type, bucket.from, bucket.to) || "Label",
        maxLength: 60,
        disabled: !canEdit,
        className: "sift-be-label",
      });
      label.addEventListener("input", () => {
        bucket.label = label.value;
        this.changed({ rerender: false, preview: false });
      });
      const from = bound("from", "Included");
      const to = bound("to", "Not included");
      const bar = element("span", { className: "sift-be-bar" });
      const count = element("span", { className: "sift-be-count", textContent: "…" });
      const actions = element("td", { className: "sift-be-row-actions" });
      if (canEdit) {
        const button = (text, title, act) => {
          const node = element("button", { type: "button", textContent: text, title, className: "sift-be-icon" });
          node.addEventListener("click", act);
          return node;
        };
        actions.append(
          button("↑", "Move up", () => this.move(position, -1)),
          button("↓", "Move down", () => this.move(position, 1)),
          button("×", "Remove this bucket", () => {
            this.buckets.splice(position, 1);
            this.changed();
          }),
        );
      }
      const row = element(
        "tr",
        {},
        element("td", { className: "sift-be-position", textContent: String(position + 1) }),
        element("td", {}, label),
        element("td", {}, from),
        element("td", {}, to),
        element("td", { className: "sift-be-meter" }, element("span", { className: "sift-be-track" }, bar), count),
        actions,
      );
      row.parts = { from, to, bar, count };
      return row;
    }

    move(position, step) {
      const target = position + step;
      if (target < 0 || target >= this.buckets.length) return;
      [this.buckets[position], this.buckets[target]] = [this.buckets[target], this.buckets[position]];
      this.changed();
    }

    // What gets saved: empty rows dropped, empty labels named from their bounds.
    saved() {
      return this.buckets
        .filter((bucket) => bucket.label?.trim() || bucket.from != null || bucket.to != null)
        .map((bucket) => ({
          label: bucket.label?.trim() || autoLabel(this.type, bucket.from, bucket.to),
          from: bucket.from ?? null,
          to: bucket.to ?? null,
        }));
    }

    changed({ rerender = true, preview = true } = {}) {
      const saved = this.saved();
      this.input.value = JSON.stringify(saved);
      this.summarize();
      this.input.dispatchEvent(new Event("change", { bubbles: true }));
      if (rerender) this.render();
      this.checkOrder();
      if (preview) {
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.preview(), 300);
      }
    }

    checkOrder() {
      [...this.list.children].forEach((row, position) => {
        const bucket = this.buckets[position];
        if (!row.parts || !bucket) return;
        const below = isDate(this.type)
          ? String(bucket.from) < String(bucket.to) // ISO dates sort as text
          : Number(bucket.from) < Number(bucket.to);
        const inverted = bucket.from != null && bucket.to != null && !below;
        for (const input of [row.parts.from, row.parts.to]) {
          input.classList.toggle("sift-be-invalid", inverted);
          input.setCustomValidity(inverted ? "“From” must be below “To”." : "");
        }
      });
    }

    async fetchJson(params) {
      const response = await fetch(`${url}?${new URLSearchParams({ field: this.field, ...params })}`, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
      if (!response.ok || data.error) {
        const error = new Error(data.error || `HTTP ${response.status}`);
        error.needsFacet = Boolean(data.needs_facet);
        throw error;
      }
      return data;
    }

    async preview() {
      if (!this.built) return;
      const ticket = ++this.request; // only the latest answer is shown
      const saved = this.saved();
      try {
        const data = await this.fetchJson({ buckets: JSON.stringify(saved) });
        if (ticket !== this.request) return;
        this.showPreview(data, saved);
      } catch (error) {
        if (ticket !== this.request) return;
        this.status.className = `sift-be-status ${error.needsFacet ? "sift-be-warning" : "sift-be-error"}`;
        this.status.textContent = error.message;
        for (const row of this.list.children) {
          if (row.parts) row.parts.count.textContent = "—";
        }
      }
    }

    showPreview(data, saved) {
      const { documents, min, max, counts, uncovered } = data;
      this.stats.textContent =
        documents && min != null
          ? `Values from ${show(this.type, min)} to ${show(this.type, max)} in ${numbers.format(documents)} documents.`
          : "No document has a value yet.";
      // Rows that aren't saved (empty) get no count; the rest line up with counts.
      let next = 0;
      [...this.list.children].forEach((row, position) => {
        if (!row.parts) return;
        const bucket = this.buckets[position];
        const kept = bucket && (bucket.label?.trim() || bucket.from != null || bucket.to != null);
        const count = kept ? counts[next++] : null;
        row.parts.count.textContent = count == null ? "—" : numbers.format(count);
        row.parts.bar.style.width = count && documents ? `${Math.max(2, (100 * count) / documents)}%` : "0";
        row.classList.toggle("sift-be-empty", count === 0);
        row.title = count === 0 ? "No document falls in this bucket right now." : "";
      });
      this.status.className = "sift-be-status";
      if (!saved.length) {
        this.status.textContent = "";
      } else if (uncovered > 0 && thresholds(saved)) {
        // "4★ & up" style: buckets nest, and what's below the lowest is meant to be left out.
        this.status.classList.add("sift-be-info");
        this.status.textContent = `${numbers.format(uncovered)} of ${numbers.format(documents)} documents are below every threshold, as “& up” buckets intend.`;
      } else if (uncovered > 0) {
        this.status.classList.add("sift-be-warning");
        this.status.textContent = `${numbers.format(uncovered)} of ${numbers.format(documents)} documents fall in no bucket, so ticking buckets never finds them.`;
      } else {
        this.status.classList.add("sift-be-ok");
        this.status.textContent = "✓ Every document with a value is in at least one bucket.";
      }
    }

    async suggest() {
      if (this.saved().length && !confirm("Replace the current buckets with suggestions?")) return;
      this.status.className = "sift-be-status";
      this.status.textContent = "Looking at the data…";
      try {
        const data = await this.fetchJson({ suggest: "1" });
        if (!data.buckets.length) {
          this.status.textContent = "Nothing to suggest: the field has no values yet, or only one.";
          return;
        }
        this.buckets = data.buckets;
        this.changed();
      } catch (error) {
        this.status.className = "sift-be-status sift-be-error";
        this.status.textContent = error.message;
      }
    }
  }

  const editors = [...table.querySelectorAll(".sift-buckets-toggle")].map((toggle) => new Editor(toggle));
  // A field with an error in its buckets opens with the editor showing.
  for (const editor of editors) {
    if (editor.entry().querySelector(".errornote, .errorlist")) editor.open(true);
  }
  });
})();
