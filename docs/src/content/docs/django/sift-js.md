---
title: sift.js
description: Update search pages without reloads and add autocomplete to search boxes with django-sift's JavaScript module.
---

`sift.js` is a JavaScript module that ships with django-sift as a static file. It has no dependencies and needs no build step. It updates a search page as visitors type and tick filters, without reloading the page, and turns a search box into an autocomplete.

Load it as an ES module from Django's static files:

```jinja
{% load static %}
<form method="get" id="search">
  {{ form.q }}
  <div data-sift-facets>
    {% for field in form.facet_fields %}{{ field.as_field_group }}{% endfor %}
  </div>
  <div data-sift-results>
    {% for hit in hits %}<h2>{{ hit.doc.title }}</h2>{% endfor %}
  </div>
</form>

<script type="module">
  import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";

  const form = document.getElementById("search");
  searchForm(form, { mode: "html", targets: ["[data-sift-results]", "[data-sift-facets]"] });
  autocomplete(form.querySelector("[data-autocomplete-url]"));
</script>
```

The demo shop uses it on `/` in HTML mode and on `/json/` in JSON mode.

## Live search

`searchForm(form, options)` runs a search whenever the form changes. It works in one of two modes, and you must pass `mode`.

In HTML mode, it fetches your normal [`SearchView`](search-pages.md) page and swaps the elements that match `targets` into the current page. Your templates remain the only markup, and the page still works when JavaScript is off.

In JSON mode, it fetches `url`, which is a `SearchJsonView` or the DRF `SearchAPIView`. It then calls your `render(data, { form, url })` function, and you build the page from the data.

| Option | Default | Meaning |
|---|---|---|
| `mode` | | `"html"` or `"json"`. Required. |
| `targets` | `[]` | Selectors of the elements to swap. Required in HTML mode. |
| `url` | The form's `action` | The endpoint. Required in JSON mode. |
| `render` | | `render(data, { form, url })`. Required in JSON mode. |
| `debounce` | `300` | Milliseconds to wait after the last keystroke |
| `history` | `true` | Keep the address bar in sync with the search |

Typing in a text or search input waits for the debounce, then searches. Any other change, such as ticking a facet or picking a sort, searches at once. A new search cancels the one still loading.

Links inside the targets or the form that point at the same page, such as pagination links, load in place.

With `history` on, the address bar follows the search, so the back and forward buttons work. Typing replaces the current history entry, so a typed query is one step back rather than one step per keystroke. Ticking a facet, picking a sort or changing the page adds an entry. When the page loads, the form takes its values from the URL, so a shared link shows the same search.

While a search loads, the form has the class `sift-loading`.

### Controlling it from code

`searchForm()` returns an object with these methods:

| Method | What it does |
|---|---|
| `refresh()` | Searches with the form as it is, replacing the current history entry |
| `start()` | Searches with the parameters in the address bar, replacing the current history entry |
| `load(params)` | Searches with the given query parameters, adding a history entry |
| `destroy()` | Removes the event listeners and cancels a running search |

In JSON mode, call `start()` once when the page loads. Controls built from the response, such as facets, don't exist until the first response arrives.

### Events

The form dispatches these events:

| Event | `detail` |
|---|---|
| `sift:loading` | `{ url }` |
| `sift:loaded` | `{ url, data }` in JSON mode, `{ url, document }` in HTML mode |
| `sift:error` | `{ error }` |
| `sift:facet-values` | `{ facet, values, input }`, for each answer to a facet search box |

For example, to scroll to the top after each search:

```js
form.addEventListener("sift:loaded", () => window.scrollTo({ top: 0 }));
```

### Rendering from JSON

In JSON mode, `render()` receives the response of a [`SearchJsonView`](search-pages.md#a-json-endpoint). It has `hits`, `total`, paging (`page`, `num_pages`, `next_cursor`), `facets` with labels, `suggestion`, `errors`, `selected` and `form`.

`selected` lists the active filters. Each has a `label`, a `field`, and `params`: the query string without that filter.

`form` describes each form field, so the page can build the whole form from the response. Every field has a `label` and a `kind`, which is one of `query`, `facet`, `range`, `period`, `sort`, `boolean` or `other`. Depending on the kind, a field also has:

| Kind | Extra keys |
|---|---|
| `query`, `boolean`, `other` | `value` |
| `facet` | `widget`, `options` and `searchable`. The values and counts are in `facets`. |
| `range`, `period` | `names` (the two input names) and `values` |
| `sort` | `value` and `choices`, each with a `value` and a `label` |

A minimal JSON page:

```js
const results = document.getElementById("results");

searchForm(form, {
  mode: "json",
  url: "/events/search.json",
  render(data) {
    results.replaceChildren(
      ...data.hits.map((hit) =>
        Object.assign(document.createElement("li"), { textContent: hit.document.title }),
      ),
    );
  },
}).start();
```

When a [curation](../guides/relevance.md#curations) redirects a search, the response is `{"redirect": url}` and sift.js goes to that URL.

## Facet search boxes

A facet can have more values than it lists, such as hundreds of brands or authors. It can then show a search box that finds the values the list leaves out. You turn the box on with the facet's `widget_options`:

```python
brand = FacetField(
    ProductIndex.brand, widget_options={"visible": 5, "search": "always"}
)
```

`visible` is how many values show before "Show more". `search` is `"auto"`, `"always"` or `"never"`. With `"auto"`, the default, the box shows when the facet lists as many values as its `size` allows. The box is hidden until sift.js runs it.

`searchForm()` runs these boxes for you. Typing in a box sends a request to the search page with `?sift_facet=brand&sift_facet_q=ad` added to the page's own parameters. The counts therefore follow the current search. Ticking a value found this way searches as usual.

The search page answers with JSON:

```json
{
  "facet": "brand",
  "values": [
    {"value": "adidas", "key": "adidas", "label": "Adidas", "count": 31, "selected": false, "html": "<label>…</label>"}
  ]
}
```

`key` is the checkbox's value, and `html` is its markup. Values match the typed text as they're stored, not by their labels. The facet's own ticks don't narrow the values, but other filters do.

These requests count against the `autocomplete` [rate limit](security.md#rate-limiting). They run through the page's `get_base_search()`, so the page's scoping applies to them too.

If your page swaps its own markup without `searchForm()`, run the boxes with `facetSearch(root, { url, query })`. `query` is a function that returns the page's current parameters as `URLSearchParams`. Call the returned object's `reveal()` after each swap.

To answer these requests at a URL of their own, use `FacetValuesView` with the page's `form_class`.

## Autocomplete

`autocomplete(input, options)` turns a text input into an accessible combobox. It gets suggestions from an [`AutocompleteView`](search-pages.md#autocomplete). It sets the ARIA roles and handles the arrow keys, Enter, Escape and Tab.

```js
autocomplete(input, {
  render(item) {
    const row = document.createElement("span");
    row.innerHTML = item.highlighted; // escaped by the server
    row.prepend(Object.assign(document.createElement("img"), { src: item.document.image_url, alt: "" }));
    return row;
  },
  onSelect(item, { input }) {
    if (item.kind === "search") {
      input.value = item.label;
      input.form.requestSubmit();
    } else {
      location.href = `/products/${item.id}/`;
    }
  },
});
```

`item.document` holds the fields listed in the view's `document_fields`.

| Option | Default | Meaning |
|---|---|---|
| `url` | The input's `data-autocomplete-url` | The autocomplete endpoint. `QueryField(autocomplete_url=...)` sets the attribute. |
| `render(item, query)` | The highlighted label | Returns a DOM node or an HTML string. Escape anything you add to a string yourself. |
| `onSelect(item, { input })` | Fills in the label and submits the form | What choosing a suggestion does |
| `minLength` | `2` | Characters typed before suggestions appear |
| `debounce` | `150` | Milliseconds to wait after the last keystroke |
| `param` | `"q"` | The query parameter |

Suggested searches, the admin's and those other visitors made with [analytics](analytics.md) installed, are listed first. They have the class `sift-autocomplete__option--search`, and choosing one searches for it.

The suggestions are a `ul.sift-autocomplete` placed after the input, with an `li.sift-autocomplete__option` for each. The active one has `aria-selected="true"`. sift.js adds no styles, so style the list as you like.

`autocomplete()` returns an object with `close()` and `destroy()`.

## Click and conversion tracking

`searchForm()` can report which results visitors click. The search view sends these as [signals](analytics.md#signals), which the analytics app records. Mark each result with its id and its position on the page. A click anywhere inside the marked element counts:

```jinja
{% for hit in hits %}
  <article data-sift-hit="{{ hit.id }}" data-sift-position="{{ forloop.counter }}">
    <a href="{{ hit.doc.url }}">{{ hit.doc.title }}</a>
    <button data-sift-convert="add_to_cart">Add to cart</button>
  </article>
{% endfor %}
```

A `data-sift-convert` button inside a marked result reports a conversion instead of a click.

In HTML mode, only results inside the targets are tracked. In JSON mode, marked elements anywhere on the page are.

See [Analytics](analytics.md#clicks) for what is recorded.

## See also

- [Search pages](search-pages.md)
- [Autocomplete](../guides/autocomplete.md)
- [Analytics](analytics.md)
- [sift.js API reference](../reference/django/sift-js.md)
