/**
 * django-sift front-end helpers. No dependencies, no build step:
 *
 *   <script type="module">
 *     import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";
 *     searchForm(document.querySelector("#search"), {
 *       mode: "html",
 *       targets: ["[data-sift-results]", "[data-sift-facets]"],
 *     });
 *     autocomplete(document.querySelector("[data-autocomplete-url]"));
 *   </script>
 *
 * searchForm() updates results without a page reload:
 *   - mode "html" fetches the normal page and swaps the `targets` elements,
 *     so it works with any SearchView template;
 *   - mode "json" fetches `url` (a SearchJsonView or the DRF SearchAPIView)
 *     and calls `render(data, context)`; how results look is up to you.
 * autocomplete() turns an input into an accessible combobox fed by an
 * AutocompleteView.
 */


function debounced(fn, wait) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

/** Set the form's controls from URL parameters (after back/forward, or on load). */
function syncForm(form, params) {
  for (const element of form.elements) {
    if (!element.name || element.type === "submit" || element.type === "button") continue;
    const values = params.getAll(element.name);
    if (element.type === "checkbox" || element.type === "radio") {
      element.checked = values.includes(element.value);
    } else if (element.tagName === "SELECT") {
      for (const option of element.options) {
        option.selected = element.multiple ? values.includes(option.value) : values[0] === option.value;
      }
      if (!element.multiple && values.length === 0) element.selectedIndex = 0;
    } else if (element.type !== "file") {
      element.value = values[0] ?? "";
    }
  }
}

function queryOf(form, submitter = null) {
  const params = new URLSearchParams();
  // With the button that submitted, e.g. a filter's "sift_remove" button.
  for (const [name, value] of new FormData(form, submitter)) {
    if (typeof value === "string" && value !== "") params.append(name, value);
  }
  return params;
}

/**
 * @param {HTMLFormElement} form A GET form (e.g. a SearchForm).
 * @param {object} options
 * @param {"html"|"json"} options.mode Required.
 * @param {string[]} [options.targets] html mode: selectors of elements to swap.
 * @param {string} [options.url] Endpoint; html mode defaults to the form's action.
 * @param {(data: any, context: {form: HTMLFormElement, url: URL}) => void} [options.render] json mode: required.
 * @param {number} [options.debounce=300] Delay for text input, in ms.
 * @param {boolean} [options.history=true] Keep the URL in sync (back/forward work).
 *   Typing updates the current history entry rather than adding one per
 *   keystroke; picking a facet, a page or a sort adds an entry.
 */
export function searchForm(form, options = {}) {
  const { mode, targets = [], render, debounce = 300, history = true } = options;
  if (mode !== "html" && mode !== "json") {
    throw new Error('searchForm(): options.mode must be "html" or "json".');
  }
  if (mode === "html" && targets.length === 0) {
    throw new Error("searchForm(): html mode needs options.targets.");
  }
  if (mode === "json" && (typeof render !== "function" || !options.url)) {
    throw new Error("searchForm(): json mode needs options.url and options.render.");
  }
  const endpoint = new URL(options.url || form.getAttribute("action") || location.pathname, location.href);
  let controller = null;

  const emit = (name, detail) => form.dispatchEvent(new CustomEvent(`sift:${name}`, { detail }));

  // How a load changes history: "push" a new entry, "replace" the current
  // one, or "none" (back/forward, which already moved through history).
  async function load(params, { history: entry = "push", typing = false } = {}) {
    controller?.abort();
    controller = new AbortController();
    const url = new URL(endpoint);
    url.search = params.toString();
    form.classList.add("sift-loading");
    emit("loading", { url });
    try {
      const response = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: mode === "json" ? "application/json" : "text/html" },
      });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      if (response.redirected) {
        // The server's clean URL of what's left (after a "sift_remove"
        // button): the form and the address follow it.
        params = new URL(response.url).searchParams;
        syncForm(form, params);
      }
      if (mode === "json") {
        const data = await response.json();
        render(data, { form, url });
        emit("loaded", { url, data });
      } else {
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        for (const selector of targets) {
          const fresh = page.querySelector(selector);
          const current = document.querySelector(selector);
          if (fresh && current) current.replaceChildren(...fresh.childNodes);
        }
        emit("loaded", { url, document: page });
      }
      if (history && entry !== "none") {
        const visible = new URL(location.href);
        visible.search = params.toString();
        const same = visible.search === location.search;
        // Keep typing in one entry: replace while the current entry is typed text.
        const replace = entry === "replace" || same || (typing && window.history.state?.siftTyping);
        window.history[replace ? "replaceState" : "pushState"]({ sift: true, siftTyping: typing }, "", visible);
      }
    } catch (error) {
      if (error.name !== "AbortError") emit("error", { error });
    } finally {
      form.classList.remove("sift-loading");
    }
  }

  const fromForm = () => load(queryOf(form));
  const typed = debounced(() => load(queryOf(form), { typing: true }), debounce);
  // Delegated, so listeners survive the swapped markup.
  const onInput = (event) => {
    if (event.target.matches("input[type=search], input[type=text]")) typed();
  };
  const onChange = (event) => {
    if (!event.target.matches("input[type=search], input[type=text]")) fromForm();
  };
  const onSubmit = (event) => {
    event.preventDefault();
    load(queryOf(form, event.submitter));
  };
  // Pagination and other links that point at the search page itself,
  // inside the swapped targets or the form.
  const onClick = (event) => {
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.metaKey || event.ctrlKey || event.button !== 0) return;
    const href = new URL(link.href);
    if (href.origin !== location.origin || href.pathname !== location.pathname) return;
    if (!form.contains(link) && !targets.some((selector) => link.closest(selector))) return;
    event.preventDefault();
    syncForm(form, href.searchParams);
    load(href.searchParams);
  };
  const onPopState = () => {
    const params = new URLSearchParams(location.search);
    syncForm(form, params);
    load(params, { history: "none" });
  };

  // Start from the URL, so a shared or reloaded link shows the same search.
  if (history && location.search) syncForm(form, new URLSearchParams(location.search));

  form.addEventListener("input", onInput);
  form.addEventListener("change", onChange);
  form.addEventListener("submit", onSubmit);
  document.addEventListener("click", onClick);
  if (history) window.addEventListener("popstate", onPopState);

  return {
    /** Search with the form as it is, updating the current history entry. */
    refresh: () => load(queryOf(form), { history: "replace" }),
    load: (params) => load(new URLSearchParams(params)),
    destroy() {
      controller?.abort();
      form.removeEventListener("input", onInput);
      form.removeEventListener("change", onChange);
      form.removeEventListener("submit", onSubmit);
      document.removeEventListener("click", onClick);
      window.removeEventListener("popstate", onPopState);
    },
  };
}

let ids = 0;

/**
 * @param {HTMLInputElement} input
 * @param {object} [options]
 * @param {string} [options.url] Defaults to the input's data-autocomplete-url.
 * @param {(item: object, query: string) => Node|string} [options.render]
 *   Render one suggestion. Strings are inserted as HTML, so escape what you
 *   build. Defaults to the server's `highlighted` label (escaped server-side).
 * @param {(item: object, context: {input: HTMLInputElement}) => void} [options.onSelect]
 *   Defaults to filling in the label and submitting the input's form.
 * @param {number} [options.minLength=2]
 * @param {number} [options.debounce=150]
 * @param {string} [options.param="q"]
 */
export function autocomplete(input, options = {}) {
  const {
    url = input.dataset.autocompleteUrl,
    render = (item) => item.highlighted,
    onSelect = (item, { input: field }) => {
      field.value = item.label;
      field.form?.requestSubmit();
    },
    minLength = 2,
    debounce = 150,
    param = "q",
  } = options;
  if (!url) throw new Error("autocomplete(): pass options.url or set data-autocomplete-url.");

  const listbox = document.createElement("ul");
  listbox.id = `sift-autocomplete-${++ids}`;
  listbox.className = "sift-autocomplete";
  listbox.setAttribute("role", "listbox");
  listbox.hidden = true;
  input.after(listbox);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", listbox.id);
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("autocomplete", "off");

  let items = [];
  let active = -1;
  let controller = null;

  function close() {
    listbox.hidden = true;
    listbox.replaceChildren();
    items = [];
    active = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function highlight(index) {
    active = index;
    for (const [position, option] of [...listbox.children].entries()) {
      option.setAttribute("aria-selected", String(position === index));
    }
    if (index >= 0) input.setAttribute("aria-activedescendant", listbox.children[index].id);
    else input.removeAttribute("aria-activedescendant");
  }

  function choose(index) {
    const item = items[index];
    close();
    if (item) onSelect(item, { input });
  }

  function show(results, query) {
    items = results;
    listbox.replaceChildren(
      ...results.map((item, position) => {
        const option = document.createElement("li");
        option.id = `${listbox.id}-${position}`;
        option.className = "sift-autocomplete__option";
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        const content = render(item, query);
        if (content instanceof Node) option.append(content);
        else option.innerHTML = content;
        option.addEventListener("mousedown", (event) => {
          event.preventDefault(); // keep focus in the input
          choose(position);
        });
        return option;
      })
    );
    listbox.hidden = results.length === 0;
    input.setAttribute("aria-expanded", String(results.length > 0));
    active = -1;
  }

  const fetchSuggestions = debounced(async () => {
    const query = input.value.trim();
    controller?.abort();
    if (query.length < minLength) return close();
    controller = new AbortController();
    const target = new URL(url, location.href);
    target.searchParams.set(param, query);
    try {
      const response = await fetch(target, { signal: controller.signal, headers: { Accept: "application/json" } });
      if (response.ok) show((await response.json()).results, query);
    } catch (error) {
      if (error.name !== "AbortError") close();
    }
  }, debounce);

  const onKeyDown = (event) => {
    if (listbox.hidden) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      highlight((active + 1) % items.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      highlight(active <= 0 ? items.length - 1 : active - 1);
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(active);
    } else if (event.key === "Escape") {
      // Close the suggestions and keep the text: search inputs clear
      // themselves on Escape, which only a second Escape should do.
      event.preventDefault();
      close();
    } else if (event.key === "Tab") {
      close();
    }
  };
  const onBlur = () => setTimeout(close, 100);

  input.addEventListener("input", fetchSuggestions);
  input.addEventListener("keydown", onKeyDown);
  input.addEventListener("blur", onBlur);

  return {
    close,
    destroy() {
      controller?.abort();
      close();
      listbox.remove();
      input.removeEventListener("input", fetchSuggestions);
      input.removeEventListener("keydown", onKeyDown);
      input.removeEventListener("blur", onBlur);
    },
  };
}
