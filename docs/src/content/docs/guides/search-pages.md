---
title: Search pages
description: Build Django search pages with search forms and views - facets, ranges, sorting, pagination and templates.
---

A search page is a `SearchForm` and a `SearchView`. The form turns query parameters into a search. The view runs it and renders a template.

```python
# events/forms.py
import django_sift as sift
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField

from .sift import EventIndex


class EventSearchForm(SearchForm):
    q = QueryField()
    venue = FacetField(EventIndex.venue)
    genre = FacetField(EventIndex.genres, size=20, labels={"jazz": "Jazz & blues"})
    price = RangeField(EventIndex.price)  # inputs price_min and price_max
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "soonest": ("Soonest", EventIndex.starts_at.asc()),
        }
    )

    class Meta:
        index = EventIndex
```

```python
# events/views.py
from django_sift.views import SearchView

from .forms import EventSearchForm


class EventSearchView(SearchView):
    form_class = EventSearchForm
    template_name = "events/search.html"
    paginate_by = 20
```

```jinja
{# events/templates/events/search.html #}
<form method="get" id="search">
  {{ form.q }} <label>Sort {{ form.sort }}</label>
  {% include "sift/selected.html" %}
  {% for field in form.facet_fields %}{{ field.as_field_group }}{% endfor %}
  {% for field in form.other_fields %}{{ field.as_field_group }}{% endfor %}
  <button>Search</button>
</form>

{% if suggestion %}<p>Did you mean <a href="?q={{ suggestion.text|urlencode }}">{{ suggestion }}</a>?</p>{% endif %}
<p>{{ results.total }} events</p>
{% for hit in hits %}
  <h2>{{ hit.doc.title }}</h2>
{% empty %}
  <p>No events match. Try fewer filters.</p>
{% endfor %}

{% if is_paginated %}{# page_obj and paginator are Django's own #}
  {% if page_obj.has_next %}<a href="?{{ request.GET.urlencode }}&page={{ page_obj.next_page_number }}">Next</a>{% endif %}
{% endif %}
```

`sift/selected.html` shows the active filters as buttons that remove them, with a "Clear all".

Facet fields fill their choices, with counts, from the results. Invalid fields are left out of the search and show their errors; one bad parameter never breaks the page.

## Generate the form

`searchform_factory()` builds a form from the index's fields, like `modelform_factory`:

```python
from django_sift.forms import searchform_factory

EventSearchForm = searchform_factory(EventIndex)
EventSearchForm = searchform_factory(
    EventIndex, facets=["venue"], ranges=["price"], sorts=["starts_at"]
)
```

It includes a text box `q`, a facet per facetable field, a range per filterable number or date field, and a sort over the sortable fields. `facets=`, `ranges=` and `sorts=` limit them. `buckets=` shows a field as [named ranges](facets.md#buckets-named-ranges).

A view with `index = EventIndex` and no `form_class` uses the index's default form, which admins can adjust in the search console.

## Form fields

| Field | Renders | Applies |
|---|---|---|
| `QueryField(fields=..., profile=..., syntax=False, autocomplete_url=...)` | A search input | A text search |
| `FacetField(field, multi=True, size=10, labels=..., show_counts=True)` | Checkboxes with counts | A terms facet with the ticked values selected |
| `FacetField(param=sift.params.Buckets(field, [...]))` | Checkboxes of named ranges | The ticked ranges |
| `RangeField(field)` | `<name>_min` and `<name>_max` inputs | `field.range(min, max)` |
| `PeriodField(field, relation="covers")` | `<name>_from` and `<name>_to` date inputs | A [period](nested-fields.md#periods-availability-and-date-spans) filter: `covers`, `overlaps` or `within` |
| `SortField({key: (label, sort)})` | A select. The first option is the default. | `order_by(...)` |

Each field wraps the `python_sift.params` parameter of the same name: `QueryField` a `Query`, `FacetField` a `Facet` (or `Buckets`), `RangeField` a `Range`, `PeriodField` a `Period`, `SortField` a `Sort`. Pass one as `param=` to share a definition with other frameworks.

`FacetField` only accepts facetable fields, and `RangeField` only numbers and dates, so a type checker catches a facet on a text field. Values are converted to the field's type: an integer facet gets integers.

More `FacetField` options:

| Option | Default | Meaning |
|---|---|---|
| `max_selected` | `20` | The most values one request may tick |
| `hide_empty` | `True` | Leave the facet off the page when it has no values and nothing ticked |
| `widget_options` | `{}` | The widget's own settings. Checkboxes take `visible` (values before "Show more") and `search` (`"auto"`, `"always"`, `"never"`: a box to search the values). |

### Your own fields

Mix `SearchInput` into a Django field and implement `apply()`:

```python
from django import forms
from django_sift.forms import SearchInput


class OnSaleField(SearchInput, forms.BooleanField):
    def apply(self, search, value):
        return search.filter(ProductIndex.discount > 0) if value else search
```

Implement `update_from(results)` too if the field shows something from the results.

### Form `Meta` options

| Option | Meaning |
|---|---|
| `index` | The index to search. Required. |
| `max_filters` | The most filter values one request may set. Default 30. |
| `pick_within` | Nested fields whose facets pick within one element; `[]` for none. See [Object and nested fields](nested-fields.md#facets-that-pick-within-one-element). |
| `manageable`, `key`, `title`, `locked` | Let admins adjust the form. See [below](#let-admins-adjust-a-form). |

## Views

| View | Responds with |
|---|---|
| `SearchView`, `AsyncSearchView` | A rendered template |
| `SearchJsonView`, `AsyncSearchJsonView` | JSON: hits, totals, paging, facets with labels, errors, and the form's description |
| `AutocompleteView`, `AsyncAutocompleteView` | Suggestions; see [Autocomplete](autocomplete.md#an-autocomplete-endpoint-django) |
| `FacetValuesView`, `AsyncFacetValuesView` | One facet's values matching typed text |

The template gets `form`, `results`, `hits`, `page_obj`, `paginator`, `is_paginated` and `suggestion` (a "did you mean" when nothing was found). With `load_objects = True`, also `object_list`: the model instances in hit order. Invalid or out-of-range page numbers are a 404.

The views build on Django's `FormMixin` and pagination, so `get_form_class()`, `get_form_kwargs()`, `get_initial()`, `prefix`, `paginate_by`, `get_paginate_by()`, `paginator_class` and `page_kwarg` work as usual.

| Attribute | Default | Meaning |
|---|---|---|
| `form_class` | | The search form |
| `index` | | Without a `form_class`: use this index's default form |
| `paginate_by` | `20` | Hits per page |
| `max_results` | `10_000` | How deep paging may go |
| `load_objects` | `False` | Put the model instances in the context |
| `using` | `None` | A backend alias other than the index's first |
| `follow_redirects` | `True` | Follow redirects set by [curations](relevance.md#curations-pinned-and-hidden-results) |
| `filterset_class` | `None` | A [django-filter](apis.md#django-filter) filterset, applied after the form |
| `search_throttle_scope` | `"search"` | The [rate limit](security.md#rate-limiting) to use; `None` exempts the view |

### Scope and adjust the search

Override `get_base_search()` to scope what the page can find. It runs before the form applies:

```python
class EventSearchView(SearchView):
    form_class = EventSearchForm

    def get_base_search(self):
        return super().get_base_search().filter(EventIndex.site == self.request.site.pk)
```

Override `get_search(form)` to add to the search after the form applied, for example highlighting:

```python
def get_search(self, form):
    return super().get_search(form).highlight(EventIndex.title, EventIndex.description)
```

`get_base_search()` takes no arguments on every view: search pages, JSON, autocomplete and the DRF view. So one mixin can scope them all. See [Security](security.md#scope-searches-per-user).

### Pages about one value

Category pages often share a search form: `/events/c/jazz/`. The view passes its URL's values to the form as `context`, so admin rules and curations know what the page is about:

```python
path("events/c/<slug:genre>/", EventSearchView.as_view())
```

Filter the search yourself in `get_base_search()` using `self.kwargs["genre"]`. Add more context with `form_context` or `get_form_context()`.

## A JSON endpoint

```python
from django_sift.views import SearchJsonView


class EventSearchJson(SearchJsonView):
    form_class = EventSearchForm
    document_fields = ["title", "venue", "starts_at"]  # or "__all__"
```

`document_fields` is required, so internal fields are never published by accident. With a list, only those fields are fetched from the engine. The response includes `form`: every field's label, kind, value and choices, so JavaScript can build the whole form. [sift.js](sift-js.md) uses it in JSON mode.

## Reuse search parameters

Django forms are built on [`sift.SearchParams`](apis.md#any-framework-searchparams). If you already have a `SearchParams` class for another framework, make a form from it:

```python
from django_sift.forms import form_for

EventSearchForm = form_for(EventSearch)
```

Outside a view, use the form directly:

```python
form = EventSearchForm(data=request.GET)
results = form.apply_to(EventIndex.search()).execute()  # or a scoped search
form.update_from(results)  # fill facet choices
```

## Let admins adjust a form

A form written in code can let admins adjust it in the search console: hide, relabel and reorder entries, resize facets, add facets for other fields, use buckets or value groups, pick widgets. Changes apply on save, without a deploy.

```python
class ProductSearchForm(SearchForm):
    q = QueryField()
    brand = FacetField(ProductIndex.brand)
    price = RangeField(ProductIndex.price)

    class Meta:
        index = ProductIndex
        manageable = True
        key = "shop.products"  # stable: the admin's settings are stored under it
        title = "Shop search"
        locked = ["q"]  # entries admins can't change
```

- Whatever the admin leaves alone follows the code, so code changes still arrive.
- A subclass that keeps the `key` keeps the admin's settings.
- Forms without `manageable` are never touched.
- Render the form generically (`form.facet_fields`, `form.other_fields`) so entries the admin adds show up.

Admins can also add rules per page: "when genre is jazz, show venue first". See [Search console](search-console.md#search-pages).

### Swatches

A value with a colour (from value groups or value looks) renders its checkbox with `data-swatch` and a `--sift-swatch` CSS variable. To show it as a dot:

```css
input[data-swatch] { appearance: none; width: 1.1em; height: 1.1em; border-radius: 50%; background: var(--sift-swatch); border: 1px solid #0003; }
input[data-swatch]:checked { outline: 2px solid currentColor; outline-offset: 2px; }
```

## Next

- [sift.js](sift-js.md): live search without page reloads
- [Autocomplete](autocomplete.md)
- [Search APIs](apis.md): DRF and django-filter
- [Security](security.md)
