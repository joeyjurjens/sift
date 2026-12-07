---
title: sift.js
description: Live search pages and autocomplete in the browser, with no build step.
---

`sift.js` is a small ES module that ships with django-sift. It has no dependencies and needs no build step. It makes a search page update without reloads, and turns a search box into an autocomplete.

```jinja
{% load static %}
<form method="get" id="search">
  {{ form.q }}
  <div data-sift-facets>{% for field in form.facet_fields %}{{ field.as_field_group }}{% endfor %}</div>
  <div data-sift-results>{% for hit in hits %}<h2>{{ hit.doc.title }}</h2>{% endfor %}</div>
</form>

<script type="module">
  import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";

  const form = document.getElementById("search");
  searchForm(form, { mode: "html", targets: ["[data-sift-results]", "[data-sift-facets]"] });
  autocomplete(form.querySelector("[data-autocomplete-url]"));
</script>
```

## Live search: `searchForm()`

`searchForm(form, options)` runs searches as people type and tick, without page reloads. It works in two modes, and `mode` is required:

| Mode | Fetches | Then |
|---|---|---|
| `"html"` | Your normal `SearchView` page (the form's `action`, or `url`) | Swaps the elements matching `targets`. Your templates stay the only markup, and the page works without JavaScript. |
| `"json"` | `url`: a `SearchJsonView` or the DRF `SearchAPIView` | Calls `render(data, { form, url })`, and you render as you like |

| Option | Default | Meaning |
|---|---|---|
| `mode` | | `"html"` or `"json"` |
| `targets` | `[]` | HTML mode: selectors of the elements to swap |
| `url` | the form's action | The endpoint. Required in JSON mode. |
| `render` | | JSON mode: `render(data, { form, url })` |
| `debounce` | `300` | Milliseconds to wait after typing |
| `history` | `true` | Keep the URL in sync, so back and forward work |

What it does:

- Typing is debounced, and outdated requests are cancelled.
- Pagination links inside the targets or the form load in place.
- Typing replaces the current history entry, so a typed query is one step back. Picking a facet, a sort or a page adds an entry. Back and forward restore the form and the results.
- On load, the form takes its values from the URL, so shared links show the same search.
- While loading, the form has the class `sift-loading`.

It returns `{ refresh(), start(), load(params), destroy() }`.

- `refresh()` searches with the form as it is.
- `start()` searches with what the URL says, without adding a history entry. In JSON mode, call it once on load to render the first results, since controls built from the answer (facets) don't exist yet.
- `load(params)` searches with the given query parameters.

### Events

The form dispatches:

| Event | `detail` |
|---|---|
| `sift:loading` | `{ url }` |
| `sift:loaded` | `{ url, data }` in JSON mode, `{ url, document }` in HTML mode |
| `sift:error` | `{ error }` |

```js
form.addEventListener("sift:loaded", () => window.scrollTo({ top: 0 }));
```

### Rendering a JSON page

`SearchJsonView` answers with `hits`, `total`, paging (`page`, `num_pages`, `next_cursor`), `facets` with labels, `suggestion`, `errors`, `selected` (the active filters, each with the query that drops it) and `form`. `form` describes each field's `label`, `kind` (`query`, `facet`, `range`, `period`, `sort`, `boolean`), current `value`, a range's or period's input `names`, and a sort's `choices`. A page can build the whole form from it.

```js
searchForm(form, {
  mode: "json",
  url: "/events/search.json",
  render(data) {
    results.replaceChildren(
      ...data.hits.map((hit) => Object.assign(document.createElement("li"), { textContent: hit.document.title })),
    );
  },
}).start();
```

## Facet search boxes

A facet with more values than it shows gets a search box that finds the rest, such as brands or authors. `searchForm()` runs these boxes itself. The box asks the search page, with `?sift_facet=brand&sift_facet_q=ad` plus the page's own parameters, so counts follow the current search. Each request dispatches `sift:facet-values` on the form.

For pages that swap their own markup without `searchForm()`, run the boxes with `facetSearch(root, { url, query })`, and call its `reveal()` after each swap.

Set when a box shows with `widget_options` on the `FacetField`:

```python
brand = FacetField(
    ProductIndex.brand, widget_options={"visible": 5, "search": "always"}
)
```

`visible` is how many values show before "Show more". `search` is `"auto"` (when the list is cut short, the default), `"always"` or `"never"`.

A view's facet search answers JSON like `{"facet": "brand", "values": [{"value": "adidas", "label": "Adidas", "count": 31, "selected": false, "html": "<label>…"}]}`. These requests count against the `autocomplete` rate limit and run through the page's `get_base_search()`, so its scoping applies. For a URL of its own, use `FacetValuesView` with the page's `form_class`.

## Autocomplete

`autocomplete(input, options)` turns a text input into an accessible combobox fed by an [`AutocompleteView`](autocomplete.md#an-autocomplete-endpoint-django). It handles ARIA roles, arrow keys, Enter and Escape.

```js
autocomplete(input, {
  render(item) {
    const row = document.createElement("span");
    row.innerHTML = item.highlighted; // already escaped by the server
    row.prepend(Object.assign(document.createElement("img"), { src: item.document.image_url, alt: "" }));
    return row;
  },
  onSelect(item) {
    location.href = `/products/${item.id}/`;
  },
});
```

| Option | Default | Meaning |
|---|---|---|
| `url` | the input's `data-autocomplete-url` | The autocomplete endpoint. `QueryField(autocomplete_url=...)` sets the attribute. |
| `render(item, query)` | the highlighted label | Return a DOM node, or an HTML string. Escape what you add yourself. |
| `onSelect(item, { input })` | fill in the label and submit | What choosing a suggestion does |
| `minLength` | `2` | Characters before suggesting |
| `debounce` | `150` | Milliseconds to wait after typing |
| `param` | `"q"` | The query parameter |

Suggested searches (from [analytics](analytics.md)) are listed first, with the class `sift-autocomplete__option--search`; choosing one searches it.

The list is a `ul.sift-autocomplete` after the input, with `li.sift-autocomplete__option` items. `aria-selected` marks the active one. Style it as you like.

## Click and conversion tracking

With [analytics](analytics.md) on, mark each result so `searchForm()` can report clicks:

```jinja
<a href="{{ hit.doc.url }}" data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">{{ hit.doc.title }}</a>
<button data-sift-convert="add_to_cart">Add to cart</button>
```

## Next

- [Search pages](search-pages.md)
- [Autocomplete and suggestions](autocomplete.md)
- [Analytics](analytics.md)
