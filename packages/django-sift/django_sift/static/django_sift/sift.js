/**
 * django-sift front-end helpers. No dependencies, no build step:
 *
 *   <script type="module">
 *     import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";
 *     searchForm(document.querySelector("#search"), {
 *       mode: "html",
 *       targets: ["[data-sift-results]", "[data-sift-facets]"],
 *     });
 *     autocomplete(document.querySelector("[data-autocomplete-url]"), { mode: "html" });
 *   </script>
 *
 * searchForm() updates results without a page reload:
 *   - mode "html" fetches the normal page and swaps the `targets` elements,
 *     so it works with any SearchView template;
 *   - mode "json" fetches `url` (a SearchJsonView or the DRF SearchAPIView)
 *     and calls `render(data, context)`; how results look is up to you.
 * It also runs the search boxes of long facets (`data-sift-facet-search`,
 * see the checkboxes widget): typing asks the page for the facet's values
 * (`?sift_facet=…&sift_facet_q=…`), shows the listed ones that match and
 * adds the ones the list left out; ticking one searches as usual. Each
 * answer is also a `sift:facet-values` event, for pages rendering their own.
 * autocomplete() turns an input into an accessible combobox showing the
 * dropdown an AutocompleteView answers: in mode "html" its template's
 * markup, in mode "json" what `render(data)` draws (by default the same
 * markup, renderSuggestions()). django_sift/suggestions.css styles it.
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

function shown(element, visible) {
  // `hidden` alone loses to a stylesheet's `display`.
  element.hidden = !visible;
  element.style.display = visible ? "" : "none";
}

/** Show the facet search boxes, which stay hidden without JavaScript. */
function revealFacetSearch(root) {
  for (const input of root.querySelectorAll("[data-sift-facet-search][hidden]")) input.hidden = false;
}

const isFacetSearch = (element) => element.matches?.("[data-sift-facet-search]");

/**
 * Run the search boxes of long facets inside `root` (`data-sift-facet-search`,
 * see the checkboxes widget). Typing asks `url` for the facet's values,
 * with the page's current search, then shows the listed values that match
 * (ticked ones still count) and adds those the list left out, from the
 * server's markup; an empty box shows the list again. Each answer is also
 * a `sift:facet-values` event on `root`. searchForm() runs it for you.
 *
 * @param {HTMLElement} root A form, or an element whose markup gets swapped.
 * @param {object} options
 * @param {string|URL} options.url A search page (or a FacetValuesView).
 * @param {() => URLSearchParams} options.query The page's current search.
 * @param {number} [options.debounce=200]
 * @returns {{reveal(): void, destroy(): void}} Call reveal() after swapping
 *   new markup in: the boxes are hidden until JavaScript runs them.
 */
export function facetSearch(root, { url, query, debounce = 200 } = {}) {
  let controller = null;

  async function find(input) {
    const facet = input.closest("[data-sift-facet]");
    const list = facet?.querySelector("[data-sift-facet-options]");
    if (!list) return;
    const none = facet.querySelector("[data-sift-facet-none]");
    const more = list.querySelector("details");
    const text = input.value.trim();
    controller?.abort();
    for (const found of list.querySelectorAll("[data-sift-found]")) {
      if (!found.querySelector("input:checked")) found.remove();
    }
    if (!text) {
      for (const option of list.querySelectorAll("[data-sift-option]")) shown(option, true);
      if (more && more.dataset.siftOpen !== undefined) {
        more.open = more.dataset.siftOpen === "true";
        delete more.dataset.siftOpen;
      }
      if (none) shown(none, false);
      return;
    }
    controller = new AbortController();
    const params = query();
    params.set("sift_facet", input.dataset.siftFacetSearch);
    params.set("sift_facet_q", text);
    const target = new URL(url, location.href);
    target.search = params.toString();
    try {
      const response = await fetch(target, {
        signal: controller.signal,
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      const data = await response.json();
      const keys = new Set(data.values.map((item) => item.key));
      const listed = new Set();
      for (const option of list.querySelectorAll("[data-sift-option]")) {
        const value = option.querySelector("input")?.value;
        shown(option, keys.has(value));
        listed.add(value);
      }
      for (const item of data.values) {
        if (listed.has(item.key) || !item.html) continue;
        const template = document.createElement("template");
        template.innerHTML = item.html.trim();
        const option = template.content.firstElementChild;
        if (!option) continue;
        option.dataset.siftFound = "";
        list.append(option);
      }
      if (more) {
        more.dataset.siftOpen ??= String(more.open);
        more.open = true;
      }
      if (none) shown(none, data.values.length === 0);
      root.dispatchEvent(
        new CustomEvent("sift:facet-values", { detail: { facet: data.facet, values: data.values, input } }),
      );
    } catch (error) {
      if (error.name !== "AbortError") root.dispatchEvent(new CustomEvent("sift:error", { detail: { error } }));
    }
  }

  const typed = debounced(find, debounce);
  const onInput = (event) => {
    if (isFacetSearch(event.target)) typed(event.target);
  };
  // Enter in a facet's search box finds values; it doesn't submit the form.
  const onKeyDown = (event) => {
    if (event.key === "Enter" && isFacetSearch(event.target)) event.preventDefault();
  };
  root.addEventListener("input", onInput);
  root.addEventListener("keydown", onKeyDown);
  revealFacetSearch(root);
  return {
    reveal: () => revealFacetSearch(root),
    destroy() {
      controller?.abort();
      root.removeEventListener("input", onInput);
      root.removeEventListener("keydown", onKeyDown);
    },
  };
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
  // The search the shown results came from, for counting clicks on them.
  let shownSearch = new URLSearchParams(location.search);

  // What the visitor searched just before, sent along so the site can see
  // what people try after a search that didn't help ("couch", then "sofa").
  // Kept in this tab for a few minutes; never in the address.
  const textName = form.querySelector("input[type=search]")?.name || "q";
  const memory = `sift:previous:${endpoint.pathname}`;
  const rephrased = (url, params) => {
    const text = (params.get(textName) || "").trim();
    try {
      const saved = JSON.parse(sessionStorage.getItem(memory) || "null");
      if (saved && saved.text !== text && Date.now() - saved.at < 10 * 60 * 1000) {
        url.searchParams.set("sift_previous", saved.text);
      }
      if (text) sessionStorage.setItem(memory, JSON.stringify({ text, at: Date.now() }));
    } catch {
      // Storage off (private modes): nothing to remember.
    }
  };

  const emit = (name, detail) => form.dispatchEvent(new CustomEvent(`sift:${name}`, { detail }));

  // How a load changes history: "push" a new entry, "replace" the current
  // one, or "none" (back/forward, which already moved through history).
  async function load(params, { history: entry = "push", typing = false } = {}) {
    controller?.abort();
    controller = new AbortController();
    const url = new URL(endpoint);
    url.search = params.toString();
    // While typing, a search the admin redirects ("returns" to the returns
    // page) shows results; submitting it goes there.
    if (typing) url.searchParams.set("sift_typing", "1");
    else rephrased(url, params);
    form.classList.add("sift-loading");
    emit("loading", { url });
    try {
      const response = await fetch(url, {
        signal: controller.signal,
        headers: { Accept: mode === "json" ? "application/json" : "text/html" },
      });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      if (response.redirected && new URL(response.url).pathname !== url.pathname) {
        location.assign(response.url);
        return;
      }
      if (response.redirected) {
        // The server's clean URL of what's left (after a "sift_remove"
        // button): the form and the address follow it.
        params = new URL(response.url).searchParams;
        syncForm(form, params);
      }
      shownSearch = params;
      settle(typing);
      if (mode === "json") {
        const data = await response.json();
        if (data.redirect) {
          location.assign(data.redirect);
          return;
        }
        render(data, { form, url });
        emit("loaded", { url, data });
      } else {
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        for (const selector of targets) {
          const fresh = page.querySelector(selector);
          const current = document.querySelector(selector);
          if (fresh && current) current.replaceChildren(...fresh.childNodes);
        }
        values.reveal();
        for (const selector of targets) {
          const current = document.querySelector(selector);
          if (current) revealFacetSearch(current);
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

  const values = facetSearch(form, {
    url: endpoint,
    query: () => queryOf(form),
    debounce: Math.min(debounce, 200),
  });

  const fromForm = () => load(queryOf(form));
  const typed = debounced(() => load(queryOf(form), { typing: true }), debounce);
  // Delegated, so listeners survive the swapped markup. Facet search boxes
  // are facetSearch()'s.
  const onInput = (event) => {
    if (isFacetSearch(event.target)) return;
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
    clicked(event);
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const href = new URL(link.href);
    if (href.origin !== location.origin || href.pathname !== location.pathname) return;
    if (!form.contains(link) && !targets.some((selector) => link.closest(selector))) return;
    event.preventDefault();
    syncForm(form, href.searchParams);
    load(href.searchParams);
  };
  // A result marked data-sift-hit="<id>" data-sift-position="<n>" tells
  // the search view it was clicked (Insights counts clicks per search, and
  // the visitor's session remembers it, for a purchase later to count for
  // this search). A button in the result marked data-sift-convert="<kind>"
  // ("add_to_cart") counts that conversion instead, at once.
  // In html mode only results in the targets count; in json mode, any.
  const clicked = (event) => {
    const hit = event.target.closest?.("[data-sift-hit]");
    if (!hit || event.defaultPrevented) return;
    if (mode === "html" && !targets.some((selector) => hit.closest(selector))) return;
    const position = Number.parseInt(hit.dataset.siftPosition, 10);
    if (!Number.isInteger(position) || position < 1 || !navigator.sendBeacon) return;
    const url = new URL(endpoint);
    url.search = shownSearch.toString();
    const body = new FormData();
    body.set("sift_click", String(position));
    body.set("sift_hit", hit.dataset.siftHit || "");
    const convert = event.target.closest("[data-sift-convert]");
    if (convert && hit.contains(convert)) body.set("sift_convert", convert.dataset.siftConvert);
    navigator.sendBeacon(url, body);
  };
  // A search typed live counts once it stays put: searches made while
  // typing aren't recorded ("cop", "copp"), so after a pause the page says
  // which one the visitor meant.
  let settling = null;
  const settle = (typing) => {
    clearTimeout(settling);
    if (!typing || !navigator.sendBeacon) return;
    settling = setTimeout(() => {
      const url = new URL(endpoint);
      url.search = shownSearch.toString();
      rephrased(url, shownSearch);
      const body = new FormData();
      body.set("sift_settled", "1");
      navigator.sendBeacon(url, body);
    }, 1500);
  };
  const onAuxClick = (event) => {
    if (event.button === 1) clicked(event);
  };
  const onPopState = () => {
    const params = new URLSearchParams(location.search);
    syncForm(form, params);
    load(params, { history: "none" });
  };

  // Start from the URL, so a shared or reloaded link shows the same search.
  if (history && location.search) syncForm(form, new URLSearchParams(location.search));

  for (const selector of targets) {
    const element = document.querySelector(selector);
    if (element) revealFacetSearch(element);
  }

  form.addEventListener("input", onInput);
  form.addEventListener("change", onChange);
  form.addEventListener("submit", onSubmit);
  document.addEventListener("click", onClick);
  document.addEventListener("auxclick", onAuxClick);
  if (history) window.addEventListener("popstate", onPopState);

  return {
    /** Search with the form as it is, updating the current history entry. */
    refresh: () => load(queryOf(form), { history: "replace" }),
    /**
     * Search with what the address says: for pages whose controls come
     * from the first answer (json mode), so a shared link keeps its filters.
     */
    start: () => load(new URLSearchParams(location.search), { history: "replace" }),
    load: (params) => load(new URLSearchParams(params)),
    destroy() {
      controller?.abort();
      values.destroy();
      form.removeEventListener("input", onInput);
      form.removeEventListener("change", onChange);
      form.removeEventListener("submit", onSubmit);
      document.removeEventListener("click", onClick);
      document.removeEventListener("auxclick", onAuxClick);
      window.removeEventListener("popstate", onPopState);
    },
  };
}

let ids = 0;

function element(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((child) => child != null));
  return node;
}

function fromHTML(html) {
  const template = document.createElement("template");
  template.innerHTML = html; // escaped by the server, with <mark> added
  return template.content;
}

/**
 * The dropdown as sift/suggestions/dropdown.html draws it, from the JSON an
 * AutocompleteView answers; json mode's default `render`.
 * @param {object} data
 * @param {{searches?: string, suggestions?: string}} [words] Headings.
 * @returns {Node|null}
 */
export function renderSuggestions(data, words = {}) {
  const searches = data.searches || [];
  const items = data.items || [];
  if (!searches.length && !items.length) return null;
  const root = element("div", "sift-suggestions");
  root.setAttribute("role", "listbox");
  root.setAttribute("aria-label", words.suggestions || "Suggestions");
  const group = (kind, label) => {
    const list = element("ul", `sift-suggestions__group sift-suggestions__group--${kind}`);
    list.setAttribute("role", "group");
    list.setAttribute("aria-label", label);
    const heading = element("li", "sift-suggestions__heading", label);
    heading.setAttribute("role", "presentation");
    heading.setAttribute("aria-hidden", "true");
    list.append(heading);
    root.append(list);
    return list;
  };
  const option = (kind, value, url) => {
    const node = element("li", `sift-suggestion sift-suggestion--${kind}`);
    node.setAttribute("role", "option");
    node.setAttribute("aria-selected", "false");
    node.dataset.siftValue = value;
    if (url) node.dataset.siftUrl = url;
    return node;
  };
  if (searches.length) {
    const list = group("searches", words.searches || "Searches");
    for (const search of searches) {
      const node = option("search", search.query);
      node.append(element("span", "sift-suggestion__title", fromHTML(search.html)));
      list.append(node);
    }
  }
  if (items.length) {
    const list = group("items", data.items_label || "Matches");
    const size = Math.max(0, ...items.flatMap((item) => item.lines.map((line) => line.picture?.width || 0)));
    if (size) root.style.setProperty("--sift-picture-size", `${size}px`);
    for (const item of items) {
      const node = option("item", item.label, item.url);
      node.dataset.siftId = item.id;
      const named = (line, ...content) => [
        line.name ? element("span", "sift-suggestion__name", `${line.name}:`) : null,
        line.name ? " " : null,
        ...content,
      ];
      const pictures = item.lines.filter((line) => line.show === "image");
      for (const line of pictures) {
        const image = element("img", "sift-suggestion__picture");
        Object.assign(image, { src: line.picture.url, width: line.picture.width, height: line.picture.height, alt: "", loading: "lazy", decoding: "async" });
        node.append(image);
      }
      if (!pictures.length && size) node.append(element("span", "sift-suggestion__picture sift-suggestion__picture--none"));
      const body = element("span", "sift-suggestion__body");
      for (const line of item.lines.filter((each) => each.show === "title" || each.show === "text")) {
        const text = element("span", `sift-suggestion__${line.show}`, ...named(line, fromHTML(line.html)));
        text.dataset.siftField = line.field;
        body.append(text);
      }
      node.append(body);
      for (const line of item.lines.filter((each) => each.show === "price")) {
        const price = element("data", "sift-suggestion__price", ...named(line, line.text));
        price.value = line.value;
        price.dataset.siftField = line.field;
        node.append(price);
      }
      list.append(node);
    }
  }
  return root;
}

/**
 * Turns a search box into an accessible combobox showing the dropdown an
 * AutocompleteView answers: suggested searches, then items.
 *
 * @param {HTMLInputElement} input
 * @param {object} options
 * @param {"html"|"json"} options.mode
 *   "html": the view answers the dropdown's HTML (its template,
 *   sift/suggestions/dropdown.html), shown as it comes. "json": it answers
 *   JSON, and `render` draws it.
 * @param {string} [options.url] Defaults to the input's data-autocomplete-url.
 * @param {(data: object, query: string) => Node|string|null} [options.render]
 *   json mode: draw the dropdown, an element with role="listbox" holding
 *   role="option" elements, each with data-sift-value (what choosing it
 *   searches for) and optionally data-sift-url (where it goes). Strings are
 *   inserted as HTML, so escape what you build. Defaults to
 *   renderSuggestions(), the same markup as the template.
 * @param {(choice: {value: string, url: string, option: Element}, context: {input: HTMLInputElement}) => void} [options.onSelect]
 *   Defaults to going to the url, or else filling in the value and
 *   submitting the input's form.
 * @param {number} [options.minLength=2]
 * @param {number} [options.debounce=150]
 * @param {string} [options.param="q"]
 */
export function autocomplete(input, options = {}) {
  const {
    mode,
    url = input.dataset.autocompleteUrl,
    render = (data) => renderSuggestions(data),
    onSelect = ({ value, url: target }, { input: field }) => {
      if (target) {
        location.href = target;
        return;
      }
      field.value = value;
      field.form?.requestSubmit();
    },
    minLength = 2,
    debounce = 150,
    param = "q",
  } = options;
  if (mode !== "html" && mode !== "json") throw new Error('autocomplete(): pass mode: "html" or "json".');
  if (!url) throw new Error("autocomplete(): pass options.url or set data-autocomplete-url.");

  const id = `sift-suggestions-${++ids}`;
  const box = element("div", "sift-suggestions-box");
  input.after(box);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("autocomplete", "off");

  let choices = [];
  let active = -1;
  let controller = null;

  function close() {
    box.replaceChildren();
    choices = [];
    active = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-controls");
    input.removeAttribute("aria-activedescendant");
  }

  function highlight(index) {
    active = index;
    for (const [position, option] of choices.entries()) {
      option.setAttribute("aria-selected", String(position === index));
    }
    if (index >= 0) {
      input.setAttribute("aria-activedescendant", choices[index].id);
      choices[index].scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }

  function choose(index) {
    const option = choices[index];
    close();
    if (option) onSelect({ value: option.dataset.siftValue ?? option.textContent.trim(), url: option.dataset.siftUrl || "", option }, { input });
  }

  function show(content) {
    box.replaceChildren();
    if (typeof content === "string") box.append(fromHTML(content));
    else if (content) box.append(content);
    const listbox = box.querySelector("[role=listbox]");
    choices = listbox ? [...listbox.querySelectorAll("[role=option]")] : [];
    active = -1;
    if (!choices.length) return close();
    listbox.id = id;
    choices.forEach((option, position) => {
      option.id = `${id}-${position}`;
      option.addEventListener("mousedown", (event) => {
        event.preventDefault(); // keep focus in the input
        choose(position);
      });
    });
    input.setAttribute("aria-controls", id);
    input.setAttribute("aria-expanded", "true");
  }

  const fetchSuggestions = debounced(async () => {
    const query = input.value.trim();
    controller?.abort();
    if (query.length < minLength) return close();
    controller = new AbortController();
    const target = new URL(url, location.href);
    target.searchParams.set(param, query);
    try {
      const response = await fetch(target, {
        signal: controller.signal,
        headers: { Accept: mode === "html" ? "text/html" : "application/json" },
      });
      if (!response.ok) return;
      if (mode === "html") show(await response.text());
      else show(render(await response.json(), query));
    } catch (error) {
      if (error.name !== "AbortError") close();
    }
  }, debounce);

  const onKeyDown = (event) => {
    if (!choices.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      highlight((active + 1) % choices.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      highlight(active <= 0 ? choices.length - 1 : active - 1);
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
      box.remove();
      input.removeEventListener("input", fetchSuggestions);
      input.removeEventListener("keydown", onKeyDown);
      input.removeEventListener("blur", onBlur);
    },
  };
}
