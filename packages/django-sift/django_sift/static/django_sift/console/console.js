// The search console's shared behaviour, on plain server-rendered pages.
//
// - In-place navigation: links and forms inside the app load their result
//   with fetch and swap the app in, so moving around feels instant and
//   keeps the page's state; history, titles and breadcrumbs follow. Anything
//   unexpected falls back to a normal page load, and everything works
//   without JavaScript.
// - Components: scripts register `sift.start(selector, init)`; each element
//   matching it is started once, on load and after every swap.
// - Forms marked data-sift-dirty say when they have unsaved changes and ask
//   before leaving with them; buttons with data-confirm ask before acting.
// - Helpers the pages' scripts share: `sift.element` builds DOM,
//   `sift.fragment` keeps a preview in step with a form, `sift.reorderable`
//   puts a list in order by dragging or with arrow buttons.
(() => {
  "use strict";

  const starters = [];
  const sift = (window.sift = {
    start(selector, init) {
      starters.push([selector, init]);
      if (document.readyState !== "loading") startIn(document);
    },
  });

  // An element with these properties and children (nulls left out).
  sift.element = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    for (const child of children) {
      if (child != null) node.append(child);
    }
    return node;
  };

  // Puts the HTML `url` answers into `target` once calls have paused for
  // `delay` ms. A newer call cancels an older request, so only the latest
  // answer shows. `body` (a function, called as the request goes) makes it a
  // POST; without one it's a GET. `swap(html, response)` places the answer
  // elsewhere than `target`'s content, `failed(error)` handles a failure
  // otherwise than by saying so in `target`.
  const fragments = new WeakMap();
  sift.fragment = (target, url, body = null, { delay = 300, swap = null, failed = null } = {}) => {
    const state = fragments.get(target) ?? {};
    fragments.set(target, state);
    clearTimeout(state.timer);
    state.timer = setTimeout(async () => {
      state.controller?.abort();
      const controller = (state.controller = new AbortController());
      target.setAttribute("aria-busy", "true");
      try {
        const response = await fetch(url, {
          ...(body ? { method: "POST", body: body() } : {}),
          headers: { Accept: "text/html" },
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
        const html = await response.text();
        if (swap) swap(html, response);
        else target.innerHTML = html;
      } catch (error) {
        if (error.name === "AbortError") return;
        if (failed) failed(error);
        else target.textContent = `The preview failed: ${error.message}`;
      } finally {
        if (state.controller === controller) target.setAttribute("aria-busy", "false");
      }
    }, delay);
  };

  // Lets the items of `list` (matching `itemSelector`) be put in order:
  // dragged, where they're draggable, or a step at a time with their
  // [data-sift-move] buttons ("-1" up, "1" down), which keyboards reach.
  // `onMoved(item)` follows every move.
  sift.reorderable = (list, itemSelector, onMoved) => {
    const itemOf = (node) => {
      const item = node?.closest?.(itemSelector);
      return item?.parentElement === list ? item : null;
    };
    list.addEventListener("click", (event) => {
      const button = event.target.closest("[data-sift-move]");
      const item = itemOf(button);
      if (!item) return;
      const up = button.dataset.siftMove === "-1";
      const sibling = up ? item.previousElementSibling : item.nextElementSibling;
      if (!sibling?.matches(itemSelector)) return;
      if (up) sibling.before(item);
      else sibling.after(item);
      button.focus();
      onMoved(item);
    });

    let dragged = null;
    list.addEventListener("dragstart", (event) => {
      const item = itemOf(event.target);
      if (!item?.draggable) return;
      dragged = item;
      event.dataTransfer.effectAllowed = "move";
      dragged.classList.add("sift-dragging");
    });
    list.addEventListener("dragover", (event) => {
      if (!dragged) return;
      event.preventDefault();
      const over = itemOf(event.target);
      if (!over || over === dragged) return;
      const after = event.clientY > over.getBoundingClientRect().top + over.offsetHeight / 2;
      if (after) over.after(dragged);
      else over.before(dragged);
    });
    list.addEventListener("dragend", () => {
      if (!dragged) return;
      const item = dragged;
      dragged = null;
      item.classList.remove("sift-dragging");
      onMoved(item);
    });
  };

  function startIn(root) {
    for (const [selector, init] of starters) {
      for (const element of root.querySelectorAll(selector)) {
        if (element.siftStarted?.has(init)) continue;
        (element.siftStarted ??= new Set()).add(init);
        try {
          init(element);
        } catch (error) {
          console.error("sift: a component failed to start", selector, error);
        }
      }
    }
  }

  // Unsaved changes. A form's save bar floats at the foot of the page's
  // column while the form has some, and leaving asks first. Controls that
  // belong to the form from outside it (form="…") count too. The bar moves
  // out of the form, to the app, so nothing between them pins it in place;
  // its buttons stay the form's through their form attribute.
  const bars = new WeakMap();
  const placeBar = (bar) => {
    const main = document.querySelector("[data-sift-main]");
    if (!main || bar.hidden) return;
    const box = main.getBoundingClientRect();
    bar.style.left = `${box.left}px`;
    bar.style.width = `${box.width}px`;
  };
  const markDirty = (form) => {
    if (form.dataset.dirtyNow === "true") return;
    form.dataset.dirtyNow = "true";
    const bar = bars.get(form);
    if (bar) {
      bar.hidden = false;
      placeBar(bar);
    }
  };
  sift.start("form[data-sift-dirty]", (form) => {
    const bar = form.querySelector("[data-sift-savebar]");
    if (bar) {
      form.id ||= `sift-form-${Math.random().toString(36).slice(2)}`;
      for (const button of bar.querySelectorAll("button")) button.setAttribute("form", form.id);
      bar.classList.add("sift-savebar-floating");
      bar.hidden = true;
      (form.closest("[data-sift-app]") || document.body).append(bar);
      bars.set(form, bar);
      const discard = bar.querySelector("[data-sift-discard]");
      if (discard) {
        discard.hidden = false;
        discard.addEventListener("click", () => {
          form.dataset.dirtyNow = "false";
          sift.reload();
        });
      }
    }
    // Sent back with errors, the form still holds the changes.
    if (form.querySelector(".errorlist li, .errornote, [role=alert]")) markDirty(form);
  });
  const formOf = (control) => control?.form ?? control?.closest?.("form");
  for (const type of ["input", "change"]) {
    document.addEventListener(type, (event) => {
      const form = formOf(event.target);
      if (form?.matches("[data-sift-dirty]") && !event.target.closest("[data-sift-not-a-change]")) {
        markDirty(form);
      }
    });
  }
  window.addEventListener("resize", () => {
    for (const bar of document.querySelectorAll(".sift-savebar-floating:not([hidden])")) placeBar(bar);
  });
  const dirtyForm = () => document.querySelector("form[data-dirty-now='true']");

  // A Yes | No pair's value: "yes", "no", or "" while neither is chosen.
  const yesNo = (group) => group.querySelector("input:checked")?.value ?? "";

  // A setting's origin, beside its control: "Default", or "Changed here"
  // with a way back, as its value matches the default (data-code) or not.
  const valueOf = (control) =>
    control.classList.contains("sift-yesno") ? yesNo(control) : control.value.trim().replace(",", ".");
  const same = (value, code) =>
    value === code || (value !== "" && code !== "" && Number(value) === Number(code));
  sift.start("[data-sift-origin]", (box) => {
    const control = box.querySelector(".sift-yesno, input:not([type=hidden]), select");
    if (!control) return;
    const fromCode = box.querySelector("[data-sift-from-code]");
    const changed = box.querySelector("[data-sift-changed]");
    const reset = box.querySelector("[data-sift-reset]");
    const code = box.dataset.code;
    const update = () => {
      const isCode = same(valueOf(control), code);
      if (fromCode) fromCode.hidden = !isCode;
      if (changed) changed.hidden = isCode;
    };
    if (reset) {
      reset.hidden = false;
      reset.querySelector("button")?.addEventListener("click", () => {
        const target = control.classList.contains("sift-yesno")
          ? control.querySelector(`input[value="${code}"]`)
          : control;
        if (!target) return;
        if (target.type === "radio") target.checked = true;
        else target.value = code;
        target.dispatchEvent(new Event("input", { bubbles: true }));
        target.dispatchEvent(new Event("change", { bubbles: true }));
        target.focus();
      });
    }
    control.addEventListener("input", update);
    control.addEventListener("change", update);
  });

  // A weight's buttons step it by a half; it never goes below `data-min`.
  sift.start(".sift-weight", (box) => {
    const input = box.querySelector("input");
    if (!input) return;
    for (const button of box.querySelectorAll("[data-step]")) {
      button.hidden = false;
      button.addEventListener("click", () => {
        const now = Number(input.value.replace(",", ".")) || 0;
        const floor = Number(input.dataset.min ?? 0);
        const next = Math.max(floor, Math.round((now + Number(button.dataset.step)) * 2) / 2);
        input.value = String(next);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }
  });

  // Words typed as chips. Enter, a comma (and for single words a space)
  // ends one; Backspace in the empty box takes the last one back. Returns
  // the box, and `set(values)` / `values()`; `onChange(values)` follows
  // every change.
  sift.tags = ({ values = [], label = "", words = false, onChange = () => {} } = {}) => {
    const split = words ? /[\s,]+/ : /[,\n]+/;
    let current = [];
    const input = sift.element("input", {
      type: "text",
      className: "sift-tags-input",
      autocomplete: "off",
      spellcheck: false,
    });
    input.setAttribute("aria-label", label);
    const box = sift.element("div", { className: "sift-tags" }, input);
    box.addEventListener("click", (event) => {
      if (event.target === box) input.focus();
    });
    const render = () => {
      for (const chip of box.querySelectorAll(".sift-tag-chip")) chip.remove();
      for (const [index, value] of current.entries()) {
        const remove = sift.element("button", { type: "button", textContent: "×" });
        remove.setAttribute("aria-label", `Remove ${value}`);
        remove.addEventListener("click", () => {
          current.splice(index, 1);
          render();
          onChange([...current]);
          input.focus();
        });
        input.before(sift.element("span", { className: "sift-tag-chip" }, sift.element("span", { textContent: value }), remove));
      }
    };
    const add = (text) => {
      const found = text.split(split).map((part) => part.trim()).filter(Boolean);
      const fresh = found.filter((value) => !current.some((had) => had.toLowerCase() === value.toLowerCase()));
      if (!fresh.length) return false;
      current.push(...fresh);
      render();
      onChange([...current]);
      return true;
    };
    const commit = () => {
      if (input.value.trim()) add(input.value);
      input.value = "";
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === "," || (words && event.key === " ")) {
        if (!input.value.trim()) {
          if (event.key === "Enter") return; // an empty Enter submits as usual
          event.preventDefault();
          return;
        }
        event.preventDefault();
        commit();
      } else if (event.key === "Backspace" && !input.value && current.length) {
        input.value = current.pop();
        render();
        onChange([...current]);
        event.preventDefault();
      }
    });
    input.addEventListener("input", () => {
      if (split.test(input.value)) commit();
    });
    input.addEventListener("blur", commit);
    // The chips are what's sent: a submit takes what's still typed too.
    input.addEventListener("sift:commit", commit);
    const api = {
      element: box,
      input,
      set(next) {
        current = [...next];
        render();
      },
      values: () => [...current],
      commit,
    };
    api.set(values);
    return api;
  };

  // A plain field of words (a textarea or text input) typed as chips; the
  // field keeps the words, comma-separated, for the server.
  sift.start("[data-sift-tags]", (field) => {
    const words = field.dataset.siftTags === "words";
    const label = field.labels?.[0]?.textContent.trim() || field.getAttribute("aria-label") || "";
    const tags = sift.tags({
      values: field.value.split(words ? /[\s,]+/ : /[,\n]+/).map((part) => part.trim()).filter(Boolean),
      label,
      words,
      onChange(values) {
        field.value = values.join(", ");
        field.dispatchEvent(new Event("input", { bubbles: true }));
      },
    });
    field.hidden = true;
    field.after(tags.element);
    for (const labelElement of field.labels || []) labelElement.htmlFor = "";
    field.form?.addEventListener("submit", () => tags.commit(), true);
  });

  // A button that shows or hides what its aria-controls names.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-sift-toggle]");
    const target = button && document.getElementById(button.getAttribute("aria-controls"));
    if (!target) return;
    target.hidden = !target.hidden;
    for (const other of document.querySelectorAll(`[data-sift-toggle][aria-controls="${target.id}"]`)) {
      other.setAttribute("aria-expanded", String(!target.hidden));
    }
    if (!target.hidden) target.querySelector("input:not([type=hidden]), select, textarea")?.focus();
  });

  // Rows added in place to a formset (a template row, numbered as the next
  // form), for lists edited with "Add …" buttons rather than empty rows.
  sift.start("[data-sift-add-entry]", (button) => {
    const form = button.closest("form") || document.getElementById(button.getAttribute("form"));
    // A form of several lists marks each one's part: data-sift-formset.
    const scope = button.closest("[data-sift-formset]") || form;
    const template = scope?.querySelector("template[data-sift-entry-template]");
    const rows = scope?.querySelector("[data-sift-entries]");
    const total = scope?.querySelector("[name$=-TOTAL_FORMS]");
    if (!template || !rows || !total) return;
    const none = scope.querySelector("[data-sift-none]");
    button.hidden = false;
    button.addEventListener("click", () => {
      const index = Number(total.value);
      const holder = document.createElement("tbody");
      holder.innerHTML = template.innerHTML.replaceAll("__prefix__", String(index));
      const added = [...holder.children];
      rows.append(...added);
      total.value = String(index + 1);
      if (none) none.hidden = true;
      startIn(rows);
      added[0]?.querySelector("select, input:not([type=hidden])")?.focus();
      total.dispatchEvent(new Event("change", { bubbles: true }));
    });
  });

  // A search's rows offer the ways of matching that fit their field: a
  // keyword field matches its exact value or its start, text its words.
  // With data-sift-matching-keywords-only, only keyword rows show it.
  sift.start("[data-sift-matching] select[name$='-field']", (select) => {
    const table = select.closest("[data-sift-matching]");
    const row = select.closest("tr");
    const match = row?.querySelector("select[name$='-match']");
    if (!table || !match) return;
    const data = JSON.parse(table.dataset.siftMatching || "{}");
    const keywords = new Set(data.keywords || []);
    const onlyKeywords = table.hasAttribute("data-sift-matching-keywords-only");
    const update = () => {
      const keyword = keywords.has(select.value);
      const choices = keyword ? data.keyword : data.text;
      if (!choices) return;
      const kept = choices.some(([value]) => value === match.value) ? match.value : choices[0][0];
      match.replaceChildren(...choices.map(([value, label]) => new Option(label, value, false, value === kept)));
      const box = row.querySelector("[data-sift-keyword-match]");
      if (onlyKeywords && box) {
        box.hidden = !keyword;
        if (!keyword) match.value = "words";
      }
    };
    select.addEventListener("change", update);
  });

  // Parts shown only while a Yes | No setting is Yes: data-sift-shown-with
  // names the pair.
  sift.start("[data-sift-shown-with]", (part) => {
    const control = document.getElementById(part.dataset.siftShownWith);
    if (!control) return;
    const update = () => {
      part.hidden = yesNo(control) !== "yes";
    };
    control.addEventListener("change", update);
  });
  let submitting = false;
  window.addEventListener("beforeunload", (event) => {
    if (dirtyForm() && !submitting) event.preventDefault();
  });

  // Toasts close themselves when they're good news; any can be dismissed.
  sift.start(".sift-toast", (toast) => {
    toast.querySelector(".sift-toast-close")?.addEventListener("click", () => toast.remove());
    if (toast.classList.contains("sift-toast-success")) setTimeout(() => toast.remove(), 6000);
  });

  // Menus (details) close when you click elsewhere or press Escape.
  document.addEventListener("click", (event) => {
    for (const menu of document.querySelectorAll("details[data-sift-menu][open]")) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  });
  sift.start("details[data-sift-menu]", (menu) => {
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        menu.open = false;
        menu.querySelector("summary")?.focus();
      }
    });
  });

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-confirm]");
    if (button && !window.confirm(button.dataset.confirm)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);

  // In-place navigation.
  const app = () => document.querySelector("[data-sift-app]");
  const base = () => app()?.dataset.siftBase || "";
  const progress = document.createElement("div");
  progress.className = "sift-progress";
  progress.setAttribute("aria-hidden", "true");

  function inConsole(url) {
    return url.origin === location.origin && base() && url.pathname.startsWith(base());
  }

  function leaveDirty() {
    return !dirtyForm() || window.confirm("Leave without saving your changes?");
  }

  // Loads `url` into the app. Only when the request itself fails (offline,
  // blocked) does it answer false, so a form can be posted natively: once a
  // response came back the server has acted, and posting again repeats it.
  async function load(url, init = {}, { push = true, keepScroll = false } = {}) {
    document.body.append(progress);
    progress.classList.add("sift-progress-on");
    const posting = Boolean(init.method && init.method !== "GET");
    let response;
    try {
      response = await fetch(url, {
        ...init,
        credentials: "same-origin",
        headers: { "X-Sift-Navigation": "1", ...(init.headers || {}) },
      });
    } catch {
      progress.classList.remove("sift-progress-on");
      submitting = true;
      if (posting) return false;
      location.href = url;
      return true;
    }
    try {
      const type = response.headers.get("Content-Type") || "";
      const html = await response.text();
      const page = type.includes("text/html")
        ? new DOMParser().parseFromString(html, "text/html")
        : null;
      const incoming = page?.querySelector("[data-sift-app]");
      const finalUrl = new URL(response.url);
      if (!incoming || !inConsole(finalUrl)) {
        leaveFor(response, html, posting);
        return true;
      }
      swap(page, incoming);
      const target = finalUrl.href;
      if (push && target !== location.href) history.pushState({ sift: true }, "", target);
      else history.replaceState({ sift: true }, "", target);
      const error = app().querySelector(".errorlist, [role=alert]");
      if (error) error.scrollIntoView({ block: "center" });
      else if (!keepScroll) window.scrollTo({ top: 0 });
      focusHeading();
    } finally {
      progress.classList.remove("sift-progress-on");
    }
    return true;
  }

  // The page again as it's saved, where it is: e.g. to drop unsaved changes.
  sift.reload = () => load(location.href, {}, { push: false, keepScroll: true });

  // A response that isn't a console page: go where it is, as the browser
  // would have. A redirect's target, or a GET, is loaded by its URL; a
  // post's own answer (an error page, say) is shown as it came, unrepeated.
  function leaveFor(response, body, posting) {
    submitting = true;
    if (!posting || response.redirected) {
      location.href = response.url;
      return;
    }
    document.open();
    document.write(body);
    document.close();
  }

  function swap(page, incoming) {
    app().replaceWith(incoming);
    // The toasts' live region stays, so screen readers announce what comes in.
    const toasts = document.querySelector("[data-sift-toasts]");
    const newToasts = page.querySelector("[data-sift-toasts]");
    if (toasts && newToasts) {
      toasts.replaceChildren(...newToasts.children);
      startIn(toasts);
    }
    document.title = page.title;
    const crumbs = document.querySelector("[data-sift-crumbs]");
    const newCrumbs = page.querySelector("[data-sift-crumbs]");
    if (crumbs && newCrumbs) crumbs.replaceWith(newCrumbs);
    startIn(incoming);
  }

  function focusHeading() {
    const heading = app()?.querySelector(".sift-topbar h1, .sift-topbar h2");
    if (!heading) return;
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("a[href]");
    if (!link || link.target || link.hasAttribute("download") || link.dataset.siftNative !== undefined) return;
    if (!app()?.contains(link) && !link.closest("[data-sift-crumbs]")) return;
    const url = new URL(link.href, location.href);
    if (!inConsole(url) || (url.hash && url.pathname === location.pathname)) return;
    event.preventDefault();
    if (leaveDirty()) load(url.href);
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (event.defaultPrevented || !app()?.contains(form) || form.dataset.siftNative !== undefined) return;
    const action = new URL(form.getAttribute("action") || location.href, location.href);
    if (!inConsole(action)) return;
    event.preventDefault();
    const data = new FormData(form, event.submitter);
    const method = (form.getAttribute("method") || "get").toUpperCase();
    if (method === "GET") {
      action.search = new URLSearchParams(data).toString();
      load(action.href);
      return;
    }
    form.dataset.dirtyNow = "false";
    const done = await load(action.href, { method, body: data }, { keepScroll: true });
    if (!done) {
      // The post never reached the server: this time, the browser's own submit.
      form.dataset.siftNative = "";
      form.requestSubmit(event.submitter);
    }
  });

  window.addEventListener("popstate", () => {
    if (app() && inConsole(new URL(location.href))) load(location.href, {}, { push: false });
  });

  document.addEventListener("DOMContentLoaded", () => startIn(document));
  if (document.readyState !== "loading") startIn(document);
})();
