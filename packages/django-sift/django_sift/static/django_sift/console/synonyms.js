// A synonym rule typed as chips: words that mean the same ("tv · television"),
// or one way ("film" also finds "movie"). The rule is still the one line of
// text the server reads, "tv, television" or "film => movie", written to the
// form's own field as the chips change; without JavaScript that field is
// typed in directly.
(() => {
  "use strict";

  const parse = (rule) => {
    const [left, right] = rule.includes("=>") ? rule.split("=>", 2) : [rule, null];
    const terms = (part) => part.split(",").map((term) => term.trim()).filter(Boolean);
    return { oneWay: right !== null, from: terms(left), to: right === null ? [] : terms(right) };
  };

  window.sift.start("[data-sift-synonyms]", (editor) => {
    const plain = editor.querySelector("[data-sift-synonym-plain]");
    const field = plain?.querySelector("input");
    const ui = editor.querySelector("template[data-sift-synonym-ui]");
    if (!field || !ui) return;
    const parts = ui.content.cloneNode(true);
    const rule = parse(field.value);
    let oneWay = rule.oneWay;

    const write = () => {
      field.value = oneWay
        ? `${from.values().join(", ")} => ${to.values().join(", ")}`
        : both.values().join(", ");
      if (!both.values().length && !from.values().length && !to.values().length) field.value = "";
      field.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const slot = (name, values) => {
      const holder = parts.querySelector(`[data-sift-slot=${name}]`);
      const tags = window.sift.tags({ values, label: holder.dataset.label, onChange: write });
      holder.replaceWith(tags.element);
      return tags;
    };
    const both = slot("both", oneWay ? [] : rule.from);
    const from = slot("from", oneWay ? rule.from : []);
    const to = slot("to", rule.to);

    const show = () => {
      for (const part of editor.querySelectorAll("[data-sift-mode-part]")) {
        part.hidden = part.dataset.siftModePart !== (oneWay ? "one" : "both");
      }
    };
    editor.addEventListener("click", (event) => {
      const button = event.target.closest("[data-sift-mode]");
      if (!button) return;
      const next = button.dataset.siftMode === "one";
      if (next === oneWay) return;
      // The words come along: both ways' words become what's searched.
      if (next) {
        from.set(both.values());
        to.set([]);
      } else {
        both.set([...from.values(), ...to.values()]);
      }
      oneWay = next;
      show();
      write();
      (oneWay ? (from.values().length ? to : from) : both).input.focus();
    });

    plain.hidden = true;
    plain.after(parts);
    show();
    field.form?.addEventListener(
      "submit",
      () => {
        for (const tags of [both, from, to]) tags.commit();
      },
      true,
    );
  });
})();
