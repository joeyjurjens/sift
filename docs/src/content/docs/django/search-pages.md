---
title: Search pages
description: Build search pages in Django with search forms and views, including facets, ranges, sorting and pagination.
---

A search page in django-sift is a `SearchForm` and a `SearchView`. The form reads the query string and turns it into a search. The view runs the search and renders a template. This page covers both, plus the JSON view and the options for letting admins change a form.

The demo shop in `demo/shop/` is a complete example. See `demo/README.md` for how to run it.

## A first search page

Declare a form with a field for each thing visitors can set. Each field points at a field of your index:

```python title="events/forms.py"
import django_sift as sift
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField

from .sift import EventIndex


class EventSearchForm(SearchForm):
    q = QueryField()
    venue = FacetField(EventIndex.venue)
    genre = FacetField(EventIndex.genres, size=20, labels={"jazz": "Jazz & blues"})
    price = RangeField(EventIndex.price)
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "soonest": ("Soonest", EventIndex.starts_at.asc()),
        }
    )

    class Meta:
        index = EventIndex
```

The `price` field reads two query parameters, `price_min` and `price_max`. On a datetime field, the inputs are `datetime-local` inputs, and their values are read in the current time zone.

The view needs the form class and a template:

```python title="events/views.py"
from django_sift.views import SearchView

from .forms import EventSearchForm


class EventSearchView(SearchView):
    form_class = EventSearchForm
    template_name = "events/search.html"
    paginate_by = 20
```

Route it like any class-based view:

```python title="events/urls.py"
from django.urls import path

from .views import EventSearchView

urlpatterns = [path("events/", EventSearchView.as_view(), name="event-search")]
```

The template renders the form and the hits. The form uses `method="get"`, because a search belongs in the URL:

```jinja title="events/templates/events/search.html"
<form method="get" id="search">
  {{ form.q }} <label>Sort {{ form.sort }}</label>
  {% include "sift/selected.html" %}
  {% for field in form.facet_fields %}{{ field.as_field_group }}{% endfor %}
  {% for field in form.other_fields %}{{ field.as_field_group }}{% endfor %}
  <button>Search</button>
</form>

{% if suggestion %}
  <p>Did you mean <a href="?q={{ suggestion.text|urlencode }}">{{ suggestion }}</a>?</p>
{% endif %}

<p>{{ results.total }} events</p>
{% for hit in hits %}
  <h2>{{ hit.doc.title }}</h2>
{% empty %}
  <p>No events match. Try fewer filters.</p>
{% endfor %}

{% if is_paginated and page_obj.has_next %}
  <a href="?{{ request.GET.urlencode }}&page={{ page_obj.next_page_number }}">Next</a>
{% endif %}
```

`page_obj`, `paginator` and `is_paginated` are Django's own pagination objects, as in a `ListView`.

Facet fields get their choices and counts from the results, after the search runs. `form.facet_fields` lists the facets. `form.other_fields` lists everything that isn't a facet, the search box or the sort, such as ranges and fields you wrote yourself. Rendering the form through these two lists means fields that an admin adds also appear on the page.

When a field is invalid, the form leaves it out of the search and shows its error. The rest of the search still runs, so one bad parameter doesn't break the page.

### Removing filters

`sift/selected.html` renders the active filters, each as a button that removes it. When more than one filter is active, it also renders a "Clear all" button.

The buttons are submit buttons named `sift_remove`, not links. Crawlers follow links but don't submit forms, so they never reach the filtered pages. The view answers a `sift_remove` request with a redirect to the URL of the filters that are left. It works without JavaScript.

Include the template inside the form. To place it elsewhere on the page, pass the form's id:

```jinja
{% include "sift/selected.html" with form_id="search" %}
```

### Filtered pages and search engines

`SearchView` and `SearchJsonView` add an `X-Robots-Tag: noindex` header to any page with an active filter. There are endless combinations of filters, and crawlers shouldn't spend your search capacity on them. Set `noindex_filtered = False` on the view to turn this off.

## Generating a form from the index

`searchform_factory()` builds a form from the index's fields, much like `modelform_factory()` builds one from a model:

```python
from django_sift.forms import searchform_factory

EventSearchForm = searchform_factory(EventIndex)
```

The generated form has a text field named `q`, a facet for each facetable field, a range for each filterable number or date field, and a sort over the sortable fields. Pass `facets=`, `ranges=` and `sorts=` to limit each to the fields you name:

```python
EventSearchForm = searchform_factory(
    EventIndex, facets=["venue"], ranges=["price"], sorts=["starts_at"]
)
```

`buckets=` shows a number or date field as checkboxes of [named ranges](../guides/facets.md#buckets-named-ranges):

```python
ProductSearchForm = searchform_factory(
    ProductIndex,
    buckets={"rating": [("4 stars & up", 4, None), ("3 stars & up", 3, None)]},
)
```

In a form you write yourself, use `FacetField(param=sift.params.Buckets(ProductIndex.rating, [...]))`. In the search console, an admin can add buckets to a search page and see their counts while editing.

You can also skip the form class altogether. A view with `index = EventIndex` and no `form_class` uses the index's default form. Admins can change the default form in the [search console](search-console.md#search-pages).

## Form fields

| Field | Renders | Applies to the search |
|---|---|---|
| `QueryField(fields=..., profile=..., syntax=False, prefix_last=True, autocomplete_url=...)` | A search input | A text search |
| `FacetField(field, multi=True, size=10, labels=..., show_counts=True)` | Checkboxes with counts | A terms facet, with the ticked values selected |
| `FacetField(param=sift.params.Buckets(field, [...]))` | Checkboxes of named ranges | The ticked ranges |
| `RangeField(field)` | Inputs named `<name>_min` and `<name>_max` | `field.range(min, max)` |
| `DateRangeField(field, relation="covers")` | Date inputs named `<name>_from` and `<name>_to` | A [period](../guides/nested-fields.md#periods-availability-and-date-spans) filter. `relation` is `"covers"`, `"overlaps"` or `"within"`. |
| `SortField({key: (label, sort)})` | A select | `order_by(...)`. The first option is the default. |

`QueryField` limits the text to 200 characters by default. Pass `max_length=` to change that. `fields=` limits and weights the fields the text is matched against. `profile=` names the [search profile](../guides/relevance.md#search-profiles) to use instead. `autocomplete_url=` renders the URL as a `data-autocomplete-url` attribute for [sift.js](sift-js.md#autocomplete).

`QueryField` matches the last word typed as the start of a word as well, so a page that updates as people type shows results for "trai" before "train" is complete. A whole word ranks above the words it only starts. Pass `prefix_last=False` to match whole words only. Admins can change this per page in the [search console](search-console.md#search-pages). See [Words that are still being typed](../guides/searching.md#words-that-are-still-being-typed) for the details.

`FacetField` only accepts facetable fields, and `RangeField` only accepts number and date fields. A type checker reports a facet on a text field before you run the code. Submitted values are converted to the field's type, so an integer facet gives you integers.

Each form field wraps the parameter of the same name from `python_sift.params`. `QueryField` wraps `Query`, `FacetField` wraps `Facet` or `Buckets`, `RangeField` wraps `Range`, `DateRangeField` wraps `DateRange`, and `SortField` wraps `Sort`. You can pass a parameter as `param=` to share one definition with code outside Django. See [Search APIs](../guides/apis.md#declaring-parameters).

### Facet options

`FacetField` takes these options as well:

| Option | Default | Meaning |
|---|---|---|
| `max_selected` | `20` | The most values one request may tick |
| `hide_empty` | `True` | Leave the facet off the page when it has no values and nothing is ticked |
| `widget` | `"checkboxes"`, or `"toggle"` for yes/no fields | How the values are shown, by name or as a widget instance (see below) |
| `widget_options` | `{}` | Settings for the widget |

The built-in widgets are:

| Widget | For | Options |
|---|---|---|
| `"checkboxes"` | Any facet. The default. | `visible`: how many values show before "Show more". `search`: when to show a box for searching the values, `"auto"` (the default), `"always"` or `"never"`. |
| `"toggle"` | Yes/no fields. The default for them. | None |
| `"dropdown"` | Any facet | None |
| `"stars"` | Number fields shown as buckets, such as ratings | `out_of`: how many stars a rating is out of. The default is 5. |

```python
brand = FacetField(
    ProductIndex.brand, widget_options={"visible": 5, "search": "always"}
)
```

`"auto"` shows the search box when the facet lists as many values as its `size` allows. The box needs sift.js. See [Facet search boxes](sift-js.md#facet-search-boxes).

Each widget renders the whole facet, heading included, with `{{ field.as_field_group }}`. After the search, the field's `buckets` attribute holds the raw buckets if you want to render a facet by hand.

### Writing your own field

Any Django form field can take part in a search. Mix in `SearchInput` and implement `apply()`, which receives the search and the field's cleaned value and returns a new search:

```python
from django import forms
from django_sift.forms import SearchInput


class OnSaleField(SearchInput, forms.BooleanField):
    def apply(self, search, value):
        return search.filter(ProductIndex.discount > 0) if value else search


class ProductSearchForm(SearchForm):
    q = QueryField()
    on_sale = OnSaleField(required=False, label="On sale")

    class Meta:
        index = ProductIndex
```

If the field displays something from the results, also implement `update_from(results, value)`. The view calls it after the search runs.

### `Meta` options

| Option | Meaning |
|---|---|
| `index` | The index to search. Required. |
| `max_filters` | The most filter values one request may set. The default is 30. |
| `pick_within` | Nested fields whose facets pick within one element. Use `[]` for none. See [Object and nested fields](../guides/nested-fields.md#facets-that-pick-within-one-element). |
| `manageable`, `key`, `title`, `locked` | Let admins adjust the form. See [Let admins adjust a form](#let-admins-adjust-a-form). |

## Views

django-sift has a sync and an async version of each view:

| View | Responds with |
|---|---|
| `SearchView`, `AsyncSearchView` | A rendered template |
| `SearchJsonView`, `AsyncSearchJsonView` | JSON. See [A JSON endpoint](#a-json-endpoint). |
| `AutocompleteView`, `AsyncAutocompleteView` | Suggestions as you type. See [Autocomplete](#autocomplete). |
| `FacetValuesView`, `AsyncFacetValuesView` | The values of one facet that match some typed text. See [Facet search boxes](sift-js.md#facet-search-boxes). |

`SearchView` passes these variables to the template:

| Variable | Contents |
|---|---|
| `form` | The bound search form |
| `results` | The `Results` of the search |
| `hits` | The hits on this page |
| `page_obj`, `paginator`, `is_paginated` | Django's pagination objects |
| `suggestion` | A "did you mean" suggestion, or `None`. It's only looked up when the search found nothing. |
| `object_list` | The model instances, in hit order. Only with `load_objects = True`. |
| `filterset` | The django-filter filterset, when the view has a `filterset_class` |

An invalid page number, or one past the last page, is a 404.

The views build on Django's `FormMixin` and pagination. `get_form_class()`, `get_form_kwargs()`, `get_initial()`, `prefix`, `paginate_by`, `get_paginate_by()`, `paginator_class` and `page_kwarg` work as they do on Django's generic views.

The view attributes are:

| Attribute | Default | Meaning |
|---|---|---|
| `form_class` | | The search form |
| `index` | | Used without a `form_class`. The view then uses this index's default form. |
| `paginate_by` | `20` | Hits per page |
| `max_results` | `10_000` | How deep paging may go (page × page size) |
| `load_objects` | `False` | Load the model instances into `object_list` |
| `using` | `None` | A backend alias to use instead of the index's first |
| `follow_redirects` | `True` | Follow redirects set by [curations](../guides/relevance.md#curations) |
| `filterset_class` | `None` | A [django-filter](drf-and-django-filter.md#django-filter) filterset, applied after the form |
| `form_context` | `{}` | What every page of the view is about. See [Category pages](#category-pages). |
| `noindex_filtered` | `True` | Send `X-Robots-Tag: noindex` on filtered pages |
| `search_throttle_scope` | `"search"` | The [rate limit](security.md#rate-limiting) to use. `None` exempts the view. |
| `conversion_kinds` | `("add_to_cart",)` | The kinds a `data-sift-convert` button may report. See [Conversions from the results page](analytics.md#conversions-from-the-results-page). |
| `send_search_signals` | `True` | Send the search, click and conversion [signals](analytics.md#signals). Set it to `False` to leave the view out of analytics. See [Leaving a view out](analytics.md#leaving-a-view-out). |

### Scoping the search

Override `get_base_search()` to limit what the page can find. It returns the search before the form applies its fields:

```python
class EventSearchView(SearchView):
    form_class = EventSearchForm

    def get_base_search(self):
        return super().get_base_search().filter(EventIndex.site == self.request.site.pk)
```

`get_base_search()` takes no arguments on every view, including the JSON, autocomplete and DRF views. One mixin can therefore scope all of a site's search endpoints. See [Security](security.md#scope-searches-per-user).

### Adding to the search

Override `get_search(form)` to change the search after the form has applied its fields. This example highlights matches in two fields:

```python
class EventSearchView(SearchView):
    form_class = EventSearchForm

    def get_search(self, form):
        return (
            super().get_search(form).highlight(EventIndex.title, EventIndex.description)
        )
```

### Category pages

Category pages often share one search form, at URLs such as `/events/c/jazz/`. The view passes the URL's keyword arguments to the form as its `context`. Admin rules and curations read the context to know what the page is about.

```python
path("events/c/<slug:genre>/", GenreSearchView.as_view())
```

The context doesn't filter the search. Filter it yourself in `get_base_search()`:

```python
class GenreSearchView(EventSearchView):
    def get_base_search(self):
        return (
            super().get_base_search().filter(EventIndex.genres == self.kwargs["genre"])
        )
```

Set `form_context` on the view, or override `get_form_context()`, to add context the URL doesn't hold.

## A JSON endpoint

`SearchJsonView` runs the same form and answers with JSON:

```python
from django_sift.views import SearchJsonView


class EventSearchJson(SearchJsonView):
    form_class = EventSearchForm
    document_fields = ["title", "venue", "starts_at"]
```

`document_fields` is required. It lists the document fields to publish, or is `"__all__"` for every field. With a list, only those fields are fetched from the engine. Requiring it means internal fields are never published by accident.

The response holds:

| Key | Contents |
|---|---|
| `hits` | Each hit's `id`, `score`, `highlights` and `document` |
| `total`, `total_is_exact` | The number of matches, and whether the engine counted them exactly |
| `page`, `page_size`, `num_pages` | Paging |
| `next_cursor` | A cursor for the next page. Pass it back as `?cursor=` for keyset paging. |
| `facets` | Each facet's values, with labels, counts and whether they're ticked |
| `stats` | The minimum and maximum of fields that have them |
| `suggestion` | A "did you mean" text, or `null` |
| `errors` | The form's errors |
| `selected`, `clear` | The active filters, each with the parameters that remove it, and the parameters that clear them all |
| `form` | A description of every form field, for rendering the form in JavaScript |

A search that a curation redirects answers `{"redirect": url}`. [sift.js](sift-js.md#rendering-from-json) uses this view in JSON mode.

## Autocomplete

`AutocompleteView` returns suggestions as JSON for a search box. It searches with [`sift.Autocomplete`](../guides/autocomplete.md#searching-as-you-type), and adds suggested searches.

```python title="recipes/views.py"
from django_sift.views import AutocompleteView


class RecipeAutocomplete(AutocompleteView):
    index = RecipeIndex
    label_field = RecipeIndex.title
    document_fields = ["cuisine"]  # optional extra fields per suggestion
```

```python title="recipes/urls.py"
urlpatterns = [
    path("autocomplete/", RecipeAutocomplete.as_view(), name="recipe-autocomplete"),
]
```

A request to `/autocomplete/?q=lemon ta` returns:

```json
{
  "results": [
    {"id": "7", "label": "Lemon tart", "highlighted": "<mark>Lemon</mark> <mark>ta</mark>rt", "document": {"cuisine": "french"}}
  ],
  "searches": [
    {"query": "lemon tart recipe", "highlighted": "<mark>lemon ta</mark>rt recipe"}
  ]
}
```

| Attribute | Default | Meaning |
|---|---|---|
| `index` | | The index to search |
| `label_field` | | The field shown as each suggestion's label |
| `document_fields` | `()` | Extra document fields to include with each suggestion |
| `min_length` | `2` | Shorter queries return no suggestions |
| `max_length` | `100` | Longer queries get a 400 response |
| `limit` | `10` | The most suggestions returned |
| `searches` | `5` | How many suggested searches to add. `0` leaves them out. |
| `searches_timeout` | `60` | How many seconds suggested searches are cached |
| `query_param` | `"q"` | The query parameter |

Limit what each user can see in `get_base_search()`, the same way as on the search page. See [Security in Django](security.md#scope-searches-per-user).

To render the dropdown, use the [`autocomplete()` function of sift.js](sift-js.md#autocomplete). `QueryField(autocomplete_url=reverse_lazy("recipe-autocomplete"))` adds the endpoint's URL to the search box as `data-autocomplete-url`.

### Suggested searches

The autocomplete endpoint can also suggest whole searches. These appear under `searches` in the JSON, and `searches` on the view sets how many (5 by default, `0` for none).

Admins add suggested searches, such as the name of a campaign, in the Django admin under **Suggested searches**. Each one is offered to visitors who type its start. An admin can also hide a search so it's never suggested.

With the [analytics app](analytics.md) installed, searches other visitors made are suggested too, after the admin's own. Search text can be personal, so a search is only suggested once at least `suggest_min_visitors` different visitors (10 by default) made it within the retention period, and only if it mostly found something. See [Suggested searches](analytics.md#suggested-searches) in the analytics guide. The **Insights** section of the search console then lists the suggested searches, and you can hide or add them there as well.

## Using a form outside a view

A form works without a view. Bind it to the query string, apply it to a search, and fill in the facet choices from the results:

```python
form = EventSearchForm(data=request.GET)
results = form.apply_to(EventIndex.search()).execute()
form.update_from(results)
```

Pass a scoped search to `apply_to()` to narrow it first.

Django forms are built on [`sift.SearchParams`](../guides/apis.md#declaring-parameters). If you already have a `SearchParams` class for another framework, `form_for()` makes a form from it, so a Django page and, for example, a FastAPI endpoint share one definition:

```python
from django_sift.forms import form_for

EventSearchForm = form_for(EventSearch)
```

Going the other way, `EventSearchForm.params()` returns the form's fields as a `SearchParams` class.

## Let admins adjust a form

A form written in code can let admins adjust it in the search console. Admins can hide, relabel and reorder entries, change how many values a facet shows, add facets for other fields, use buckets or value groups, and pick widgets. Their changes apply when they save, without a deploy.

Set `manageable = True` and a `key` in the form's `Meta`:

```python
class ProductSearchForm(SearchForm):
    q = QueryField()
    brand = FacetField(ProductIndex.brand)
    price = RangeField(ProductIndex.price)

    class Meta:
        index = ProductIndex
        manageable = True
        key = "shop.products"
        title = "Shop search"
        locked = ["q"]
```

`key` is required. The admin's settings are stored under it, so keep it stable. `title` is the name the console shows. `locked` lists entries admins can't change.

The code stays the default. Anything the admin leaves alone follows the code, so later changes to the form still reach the page. A subclass that keeps the same `key` keeps the admin's settings. Forms without `manageable` are never changed by the admin.

Render the form through `form.facet_fields` and `form.other_fields`, as in the template above, so entries the admin adds show up.

Admins can also add rules that apply on some pages only, such as "when genre is jazz, show venue first". See [Search console](search-console.md#search-pages).

### Showing colour swatches

A value can have a colour, from value groups or from how values look in the console. Its checkbox then has a `data-swatch` attribute and a `--sift-swatch` CSS variable. This CSS shows such checkboxes as coloured dots:

```css
input[data-swatch] {
  appearance: none;
  width: 1.1em;
  height: 1.1em;
  border-radius: 50%;
  background: var(--sift-swatch);
  border: 1px solid #0003;
}
input[data-swatch]:checked {
  outline: 2px solid currentColor;
  outline-offset: 2px;
}
```

## See also

- [sift.js](sift-js.md) for live search without page reloads
- [Autocomplete](../guides/autocomplete.md)
- [Search APIs](../guides/apis.md) for Django REST Framework and django-filter
- [Security](../guides/security.md)
- [Forms and views reference](../reference/django/forms-and-views.md)
