# Forms, views, autocomplete and sift.js

Django pages for searching. The form fields wrap [search parameters](../search-params.md), so the conversions and limits are the same as everywhere else.

## Search forms

A `SearchForm` turns request parameters into a search. Each search field applies its own value, and facet fields fill their choices (with counts) from the results:

```python
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField


class ArticleSearchForm(SearchForm):
    q = QueryField()
    category = FacetField(ArticleIndex.category, labels={"dev": "Development"})
    topics = FacetField(ArticleIndex.topics, size=20)
    views = RangeField(ArticleIndex.views)  # inputs views_min / views_max
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )

    class Meta:
        index = ArticleIndex
```

| Field | Renders | Applies |
|---|---|---|
| `QueryField(fields=...)` | a search input | text search, optionally on given fields |
| `FacetField(index_field, multi=True, size=10, labels=..., show_counts=True)` | checkboxes, choices from the results | a terms facet with the ticked values selected |
| `RangeField(index_field)` | `<name>_min` / `<name>_max` inputs, typed from the field | `index_field.range(min, max)` |
| `PeriodField(index_field, relation="covers")` | `<name>_from` / `<name>_to` date inputs | one [period](../indexes.md#periods-availability-and-date-spans) covering (or overlapping, or within) those days |
| `FacetField(param=params.Buckets(index_field, bands))` | checkboxes of named ranges, with counts | the ticked ranges; see [buckets](#buckets-named-ranges) |
| `SortField({key: (label, sort)})` | a select; the first option is the default | `order_by(...)` |

`FacetField` only accepts fields that can be faceted, and `RangeField` only numbers and dates, so the type checker catches e.g. a facet on a `TextField`. Choice values are converted to the index field's type, so an integer facet gets integers.

Invalid fields are left out of the search and show their errors, instead of failing the whole page. After a search, a facet field's `buckets` holds the raw counts for custom rendering.

**Custom fields** mix in `SearchInput` and implement `apply()` (and optionally `update_from()`):

```python
from django import forms
from django_sift.forms import SearchInput


class InStockField(SearchInput, forms.BooleanField):
    def apply(self, search, value):
        return search.filter(ProductIndex.stock > 0) if value else search
```

The form fields wrap `sift.params`: `QueryField` wraps `Text`, `FacetField` wraps `Facet`, `RangeField` wraps `Range`, and `SortField` wraps `Sort`. Conversion, validation and limits come from there, and Django adds widgets, labels and error messages. To reuse a `SearchParams` definition, generate the form from it:

```python
from django_sift.forms import form_for

ArticleSearchForm = form_for(ArticleSearch)
ArticleSearchForm.params()  # and back: the form's fields as SearchParams
```

Outside views, use a form directly:

```python
form = ArticleSearchForm(data=request.GET)
results = form.get_search().execute()
form.update_from(results)
```

## Views

```python
from django_sift.views import SearchView


class ArticleSearchView(SearchView):
    form_class = ArticleSearchForm
    template_name = "blog/search.html"
    paginate_by = 20
    load_objects = True  # also put the model instances in the context

    def get_base_search(self):
        return (
            super().get_base_search().filter(ArticleIndex.site == self.request.site.pk)
        )
```

The template gets `form`, `results`, `hits`, `page_obj`, `paginator`, `is_paginated`, and `object_list` with `load_objects = True`. `page_obj` and `paginator` are real Django `Page` and `Paginator` objects, so existing pagination templates work. Invalid or out-of-range page numbers are a 404.

The views build on Django's own mixins, so the usual hooks apply: `FormMixin`'s `get_form_class()`, `get_form_kwargs()`, `get_initial()` and `prefix`, and `ListView`-style `paginate_by`, `get_paginate_by()`, `paginator_class` and `page_kwarg`. `max_results` (default 10,000) caps how deep paging can go.

| View | Responds with |
|---|---|
| `SearchView` / `AsyncSearchView` | a rendered template |
| `AutocompleteView` / `AsyncAutocompleteView` | JSON suggestions: `{"results": [{"id", "label"}]}` |
| `SearchJsonView` / `AsyncSearchJsonView` | JSON: hits, totals, paging, facets with labels, form errors. Set `document_fields` to a list of fields, or `"__all__"`; with a list, only those fields are fetched ([`only()`](../searching.md#results)). |
| `FacetValuesView` / `AsyncFacetValuesView` | JSON: one facet's values matching typed text, at a URL of its own; search views answer these too. See [below](#searching-facet-values). |

## Buckets: named ranges

Number and date fields can show as checkboxes of named ranges with counts, "4★ & up (136)" or "Under €50 (12)", instead of minimum and maximum inputs:

```python
ProductSearchForm = searchform_factory(
    ProductIndex,
    buckets={
        "rating": [("4★ & up", 4, None), ("3★ & up", 3, None)],
        "price": [
            ("Under €50", None, 50),
            ("€50 – 100", 50, 100),
            ("€100 & up", 100, None),
        ],
    },
)
```

Each bucket is `(label, from, to)`: "from" included, "to" not, `None` for an open end. In URLs a bucket is its bounds (`?price=..50&price=100..`), so links stay readable and survive relabelling. Several can be ticked: hits fall in any of them, and the other buckets keep their counts. The field has to be a facet, since buckets count its values. In a hand-written form, use `FacetField(param=params.Buckets(ProductIndex.rating, [...]))`.

An admin can give a [managed form](#managed-forms-adjusted-in-the-admin)'s number and date entries buckets too.

## Managed forms: adjusted in the admin

Data and forms are kept apart. What an index stores (fields, which are facets, value groups) is the index's business, set in code and on the admin's [Fields tab](admin.md#managing-fields). What a search page offers (which facets, their order, labels and sizes, buckets) belongs to its form. A form is written in code, and its author can let the admin adjust it:

```python
class ProductSearchForm(SearchForm):
    q = QueryField()
    brand = FacetField(ProductIndex.brand)
    price = RangeField(ProductIndex.price)
    sort = SortField({...})

    class Meta:
        index = ProductIndex
        manageable = True
        key = "shop.products"  # stable: the admin's settings are stored under it
        title = "Shop search"
        locked = ["q", "sort"]  # entries the admin can't change
```

The admin's [Search pages](admin.md#search-pages) builder then adjusts it on top of the code: hide, relabel, reorder, resize facets, show a number field as buckets or a keyword field's value groups, pick each facet's widget and its options, and add facets for other index fields, with a live preview. What it leaves alone follows the code, so the form's author can keep improving it, and the changes still arrive.

- **Extending in code keeps the settings.** A subclass that inherits the key is the same form, extended: a package's form (say Oscar's product search), subclassed by your project to add an input, keeps what the shop's admins set.
- **Opt-in.** Forms without `manageable` are never touched. Custom inputs (`SearchInput` subclasses) can be hidden and reordered in the admin, not defined there.
- **Every index has a default form.** A view with an `index` and no `form_class` uses it: generated from the index's fields (a facet per facetable keyword, boolean or text field, offering its value groups when it has some; a range per filterable number or date field; sorting by the sortable ones), and managed under the index's name. `django_sift.forms.managed.default_form(index)` returns it.
- **Facets without values stay off the page.** A facet with no values for the current search (and nothing ticked in it) doesn't render, so a page doesn't show "Colour" with nothing under it. `FacetField(..., hide_empty=False)` keeps it; the builder's preview shows every facet, so empty ones can still be placed.
- **Rules per page.** The builder's "Where the page changes" rows adjust entries on some pages only: *when category is shoes, show size first and hide wattage*. A rule applies when the visitor picked the value in that entry, or when the page is about it: a view passes the form its URL's values (`c/<slug:category>/` gives `category`), plus `form_context` or whatever `get_form_context()` returns. An entry hidden everywhere can show where a rule says so. Where rules disagree, showing wins. Forms made by hand take it as `SearchForm(request.GET, context={"category": "shoes"})`.
- **Templates render what the form holds.** Loop over `form.facet_fields` and `form.other_fields` (ranges, custom inputs) rather than naming fields, so entries the admin adds or changes show up. The demo's `shop/search.html` does. `SearchJsonView` describes the adjusted form in its JSON (`form`), so sift.js follows the admin too.

**Swatches.** A value group's colour comes with its checkbox: `data-swatch="#2563eb"` and a `--sift-swatch` custom property on the input, and `"swatch"` in the JSON. To show it as a coloured dot:

```css
input[data-swatch] { appearance: none; width: 1.1em; height: 1.1em; border-radius: 50%; background: var(--sift-swatch); border: 1px solid #0003; }
input[data-swatch]:checked { outline: 2px solid currentColor; outline-offset: 2px; }
```

## Autocomplete

```python
from django_sift.views import AutocompleteView


class ArticleAutocomplete(AutocompleteView):
    index = ArticleIndex
    label_field = ArticleIndex.title
    document_fields = ["category"]  # optional extra fields per suggestion
```

`GET ?q=climate pol` returns `{"results": [{"id": "7", "label": "Climate policy", "document": {"category": "news"}}], "searches": [{"query": "climate policy eu", "highlighted": "<mark>climate pol</mark>icy eu"}]}`. `searches` are searches people made, as `SEARCH_ANALYTICS` records them ([suggestions](admin.md#search-analytics)), kept in Django's cache for `searches_timeout` seconds (60) per start typed, so changes in the admin show within a minute; `searches = 0` on the view leaves them out. The async view looks them up while it searches. sift.js's `autocomplete()` lists them first, with the class `sift-autocomplete__option--search`, and choosing one searches it. Queries shorter than `min_length` (2) return no suggestions, longer than `max_length` (100) are a 400, and `limit` (10) caps the suggestions. Scope them in `get_base_search()`, as the search page ([scoping in views](security.md#per-user-scoping-in-your-views)). `QueryField(autocomplete_url=reverse_lazy("article-autocomplete"))` renders the URL as `data-autocomplete-url` on the input for your front-end code.

## Searching facet values

For a facet with too many values to list, a search box over its values ([how matching and counting work](../searching.md#searching-within-a-facets-values)). The checkboxes widget shows one when the list is cut short (the facet shows as many values as its `size`), and `sift.js` runs it; nothing else to wire:

```python
class ProductSearchForm(SearchForm):
    # Five brands, then "Show more"; a search box always, not only when cut short.
    brand = FacetField(
        ProductIndex.brand, widget_options={"visible": 5, "search": "always"}
    )
```

`widget_options` are the widget's own settings, checked by its `options_form` (a Django form): checkboxes take `visible` (values shown before a `<details>` "Show more", opened when a value in it is ticked; works without JavaScript) and `search` (`"auto"`, `"always"`, `"never"`); stars take `out_of`. The admin and the assistant set them per search page (`FormSetting.widget_options`).

The box asks the search page itself: every search view answers `GET ?sift_facet=brand&sift_facet_q=ad&q=running+shoes` (the page's own parameters along, so counts follow the current search) with `{"facet": "brand", "values": [{"value": "adidas", "key": "adidas", "label": "Adidas", "count": 31, "selected": false, "html": "<label …>"}]}`. `key` is the checkbox's value and `html` its markup from the widget's option template, without ids. The facet's own ticks don't narrow its values; other facets' do. `sift_facet` must name a `FacetField` of the form (anything else is a 400), `sift_facet_q` longer than `facet_values_max_length` (100) is a 400, and `facet_values_limit` (10) caps the values. Matching uses the indexed values, not their labels. These requests count against the `autocomplete` rate limit, and run through the page's own `get_base_search()`, so its scoping applies. Without JavaScript the box stays hidden.

For a URL of its own (a front end that isn't a search page), `FacetValuesView` answers only these:

```python
from django_sift.views import FacetValuesView


class ProductFacetValues(FacetValuesView):
    form_class = ProductSearchForm  # the search page's form
```

## JavaScript

`django_sift/static/django_sift/sift.js` is a small ES module with no dependencies and no build step:

```html
{% load static %}
<script type="module">
  import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";

  const form = document.querySelector("#search");
  searchForm(form, { mode: "html", targets: ["[data-sift-results]", "[data-sift-facets]"] });
  autocomplete(form.querySelector("[data-autocomplete-url]"));
</script>
```

**`searchForm(form, options)`** runs searches without page reloads. `mode` is required:
- `"html"` fetches your normal `SearchView` page and swaps the elements matching `targets`. Your templates stay the single source of markup, and the page also works without JavaScript.
- `"json"` fetches `url` (a `SearchJsonView` or the DRF `SearchAPIView`) and calls `render(data, {form, url})`, so you render however you like.

Typing is debounced (`debounce`, 300 ms), outdated requests are cancelled, and pagination links inside the targets or the form load in place. The form gets a `sift-loading` class while loading and dispatches `sift:loading`, `sift:loaded` and `sift:error` events. It returns `{refresh(), start(), load(params), destroy()}`. A facet's search box (see [above](#searching-facet-values)) also dispatches `sift:facet-values`. `searchForm()` runs facets' search boxes itself; for pages that swap their own markup, `facetSearch(root, {url, query})` runs them alone (call its `reveal()` after a swap).

**The URL and back/forward** (`history`, on by default):
- Typing updates the current history entry, so a typed query is one step back, not one per keystroke. Picking a facet, a sort or a page adds an entry.
- Back and forward put the form's values (text, checkboxes, selects, ranges) back and reload the results.
- On load, the form takes its values from the URL, so shared and reloaded links show the same search. In JSON mode, call `start()` once to render the first results: it searches with what the URL says, since controls built from the answer (facets) don't exist yet, and doesn't add a history entry. `refresh()` searches with the form as it is.

**Rendering a JSON form.** `SearchJsonView`'s response includes `form`: every field's `label`, `kind` (`query`, `facet`, `range`, `period`, `sort`, `boolean`), current `value`, a range's or period's input `names` and a sort's `choices`. A JavaScript page can build the whole form from it; the demo's JSON page does.

**`autocomplete(input, options)`** turns an input into an accessible combobox (ARIA roles, arrow keys, Enter, Escape) fed by an `AutocompleteView`. Escape closes the suggestions and keeps the typed text; a second Escape clears a search input as usual. It reads `data-autocomplete-url` (set by `QueryField(autocomplete_url=...)`) unless you pass `url`. By default each suggestion shows the server's `highlighted` label. Pass `render(item, query)` to build your own: return a DOM node, or an HTML string (escape what you add yourself). For example, an image from a field listed in `document_fields`:

```js
autocomplete(input, {
  render(item) {
    const row = document.createElement("span");
    row.innerHTML = item.highlighted;  // already escaped by the server
    const image = Object.assign(document.createElement("img"), { src: item.document.image_url, alt: "" });
    row.prepend(image);
    return row;
  },
  onSelect(item) { location.href = `/products/${item.id}/`; },  // default: fill in and submit
});
```

Options: `minLength` (2), `debounce` (150 ms), `param` (`"q"`). The list is a `ul.sift-autocomplete` placed after the input with `li.sift-autocomplete__option` items (`aria-selected` marks the active one); style it as you like.

