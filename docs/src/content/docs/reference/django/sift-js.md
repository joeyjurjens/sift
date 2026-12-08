---
title: sift.js API
description: The functions, options, events, data attributes and CSS classes of django-sift's JavaScript module.
---

This page lists the API of `django_sift/sift.js`. For explanations and examples, see [sift.js](../../django/sift-js.md).

```jinja
{% load static %}
<script type="module">
  import { searchForm, autocomplete, facetSearch, renderSuggestions } from "{% static 'django_sift/sift.js' %}";
</script>
```

The module exports four functions: `searchForm()`, `facetSearch()`, `autocomplete()` and `renderSuggestions()`.

## `searchForm(form, options)`

Searches whenever `form` changes, without reloading the page. `form` is a GET form, such as a rendered `SearchForm`. It throws an `Error` when the options are invalid.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `mode` | `"html"` or `"json"` | | Required. `"html"` fetches the page and swaps `targets`. `"json"` fetches `url` and calls `render`. |
| `targets` | `string[]` | `[]` | Selectors of the elements to swap. Required in HTML mode. |
| `url` | `string` | The form's `action`, else the current path | The endpoint. Required in JSON mode. |
| `render` | `(data, { form, url }) => void` | | Builds the page from the JSON response. Required in JSON mode. |
| `debounce` | `number` | `300` | Milliseconds to wait after the last keystroke in a text or search input |
| `history` | `boolean` | `true` | Keep the address bar in sync with the search, and follow the back and forward buttons |

Text and search inputs search after the debounce. Any other change, and submitting the form, searches at once. A new search aborts the one still loading. Clicks on links to the current page inside the form or the targets load in place.

When `history` is on and the address has a query string, the form takes its values from it at start.

In JSON mode, a response of `{"redirect": url}` sends the browser to `url`. In both modes, a response that was redirected to another path is followed with `location.assign()`.

`searchForm()` also runs `facetSearch()` on the form, with a debounce of at most 200 ms.

### Returned object

| Method | Meaning |
|---|---|
| `refresh()` | Searches with the form as it is, replacing the current history entry |
| `start()` | Searches with the address bar's parameters, replacing the current history entry. Call it once on a JSON page. |
| `load(params)` | Searches with `params`, anything `URLSearchParams` accepts, adding a history entry |
| `destroy()` | Aborts the running search and removes the event listeners |

### Events

Dispatched on the form:

| Event | `detail` | When |
|---|---|---|
| `sift:loading` | `{ url }` | A search starts |
| `sift:loaded` | `{ url, data }` in JSON mode, `{ url, document }` in HTML mode | A search's results are on the page. `document` is the parsed response. |
| `sift:error` | `{ error }` | A search or a facet search box request failed. Aborted requests aren't reported. |
| `sift:facet-values` | `{ facet, values, input }` | A facet search box got an answer |

### Request parameters

`searchForm()` adds these parameters to the requests it sends:

| Parameter | Meaning |
|---|---|
| `sift_typing=1` | The search was made while typing. The view doesn't send `search_performed` for it or follow curation redirects. |
| `sift_previous` | The visitor's previous search text in this tab, within the last 10 minutes |

It sends these as `navigator.sendBeacon()` POSTs to the endpoint, with the shown search as the query string:

| Fields | Sent when |
|---|---|
| `sift_click`, `sift_hit` | A result marked with `data-sift-hit` is clicked or middle-clicked |
| `sift_click`, `sift_hit`, `sift_convert` | A `data-sift-convert` element inside a marked result is clicked |
| `sift_settled=1` | A typed search stayed on the page for 1.5 seconds |

## `facetSearch(root, options)`

Runs the search boxes of long facets inside `root`. `searchForm()` calls it for you. Use it directly on a page that swaps its own markup.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `url` | `string` or `URL` | | The search page, or a `FacetValuesView` |
| `query` | `() => URLSearchParams` | | Returns the page's current search parameters |
| `debounce` | `number` | `200` | Milliseconds to wait after the last keystroke |

Typing in a box sends `sift_facet` and `sift_facet_q` with the page's parameters. Listed values that match stay visible, ticked or not. Values the list left out are added from the response's `html`. An empty box shows the list again. Enter in a box doesn't submit the form.

Each answer is dispatched on `root` as `sift:facet-values`. A failed request is dispatched as `sift:error`.

| Method | Meaning |
|---|---|
| `reveal()` | Shows the search boxes inside `root`. Call it after swapping in new markup. |
| `destroy()` | Aborts the running request and removes the event listeners |

## `autocomplete(input, options)`

Shows the list an `AutocompleteView` serves under a text input, as a combobox. It throws an `Error` without a valid `mode` or a URL.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `mode` | `"html" \| "json"` | | `"html"` shows the view's HTML as it comes. `"json"` asks for JSON and draws it with `render`. Required. |
| `url` | `string` | The input's `data-autocomplete-url` | The view |
| `render` | `(data, query) => Node \| string \| null` | `renderSuggestions(data)` | In `"json"` mode, draws the list: an element with `role="listbox"` holding `role="option"` elements. A string is inserted as HTML. |
| `onSelect` | `({ value, url, option }, { input }) => void` | Opens `url` if there is one, else sets the input's value to `value` and submits its form | What choosing an option does |
| `minLength` | `number` | `2` | Characters typed before the list is fetched |
| `debounce` | `number` | `150` | Milliseconds to wait after the last keystroke |
| `param` | `string` | `"q"` | The query parameter |

`value` is the option's `data-sift-value`, or its text. `url` is its `data-sift-url`, or `""`. The JSON is described in [Search suggestions](../../django/search-suggestions.md#in-the-browser).

The arrow keys move through the options. Enter chooses the active one. Escape and Tab close the list. A failed request closes it too.

| Method | Meaning |
|---|---|
| `close()` | Closes the list |
| `destroy()` | Aborts the running request, removes the list and removes the event listeners |

## `renderSuggestions(data, words)`

Draws the list from an `AutocompleteView`'s JSON with the same markup as its template, `sift/suggestions/dropdown.html`. Returns `null` when there's nothing to suggest. `words` can replace the English headings: `{ suggestions: "…", searches: "…" }`.

## Data attributes

| Attribute | On | Read by | Meaning |
|---|---|---|---|
| `data-autocomplete-url` | The input | `autocomplete()` | The default `url`. `QueryField(autocomplete_url=...)` renders it. |
| `data-sift-value` | An option | `autocomplete()` | What choosing it searches for |
| `data-sift-url` | An option | `autocomplete()` | Where choosing it goes |
| `data-sift-hit` | A result | `searchForm()` | The result's document id, for click tracking |
| `data-sift-position` | A result | `searchForm()` | The result's position, from 1. Clicks without a valid position aren't sent. |
| `data-sift-convert` | An element inside a result | `searchForm()` | A conversion kind, such as `add_to_cart`, sent instead of a click |
| `data-sift-facet` | A facet's container | `facetSearch()` | Marks the facet a search box belongs to |
| `data-sift-facet-search` | A facet's search input | `facetSearch()` | The facet's field name. The input starts `hidden`. |
| `data-sift-facet-options` | The list of values | `facetSearch()` | Where found values are added |
| `data-sift-option` | One value's element | `facetSearch()` | A listed value. Its `input` holds the value's key. |
| `data-sift-facet-none` | A message | `facetSearch()` | Shown when no values match |

The checkboxes widget's templates render the `data-sift-facet*` and `data-sift-option` attributes. sift.js sets `data-sift-found` on values it added, and `data-sift-open` on the facet's "Show more" `<details>` while a search box is in use.

## Classes and ARIA attributes

sift.js adds no styles; `django_sift/suggestions.css` styles the suggestions list. It sets these classes and attributes:

| Class or attribute | Element | When |
|---|---|---|
| `sift-loading` | The form | While a search loads |
| `sift-suggestions-box` | The `<div>` placed after the input | Always. It holds the list, and is empty while the list is closed. |
| `id` | The list and each option | Set by `autocomplete()`, for `aria-controls` and `aria-activedescendant` |
| `aria-selected="true"` | An option | The option is active |
| `role="combobox"`, `aria-autocomplete="list"`, `aria-expanded`, `autocomplete="off"` | The input | Set by `autocomplete()` |
| `aria-controls`, `aria-activedescendant` | The input | Set while the list is open |

The list's own classes are listed in [Search suggestions](../../django/search-suggestions.md#the-html).

## See also

- [sift.js](../../django/sift-js.md)
- [Forms and views](forms-and-views.md)
- [Analytics](../../django/analytics.md)
