---
title: Forms and views
description: The search forms, form fields, facet widgets and class-based views of django-sift.
---

This page lists the API of `django_sift.forms`, `django_sift.views` and `django_sift.widgets`. For explanations and examples, see [Search pages](../../django/search-pages.md).

```python title="events/views.py"
from django_sift.forms import FacetField, QueryField, SearchForm
from django_sift.views import SearchView


class EventSearchForm(SearchForm):
    q = QueryField()
    venue = FacetField(EventIndex.venue)

    class Meta:
        index = EventIndex


class EventSearchView(SearchView):
    form_class = EventSearchForm
    template_name = "events/search.html"
```

## `SearchForm`

`SearchForm(data=None, ..., context=None)` is a Django `Form`. Bind it to `request.GET`. Its search fields each apply their own value to the search. A field with an invalid value is left out of the search and shows its error.

`context` is a dict of what the page is about, such as `{"genre": "jazz"}`. The admin's form rules read it. Views pass it from `get_form_context()`.

### `Meta` options

| Option | Default | Meaning |
|---|---|---|
| `index` | | The index to search. Required. |
| `max_filters` | `30` | The most filter values one request may set. Over it, the form drops every filter and reports a `max_filters` error. |
| `pick_within` | Every nested field with two or more facets | Names of nested fields whose facets pick within one element. `[]` means none. See [Facets that pick within one element](../../guides/nested-fields.md#facets-that-pick-within-one-element). |
| `manageable` | `False` | Let admins adjust the form in the search console |
| `key` | | The name the admin's settings are stored under. Required with `manageable`. Two different forms with one key raise `ImproperlyConfigured`. A subclass that keeps its base's key replaces the base. |
| `title` | The class name | The name the search console shows |
| `locked` | `()` | Names of fields admins can't change |

### Attributes and methods

| Name | Meaning |
|---|---|
| `context` | The `context` the form was created with |
| `removed` | `True` when the request held a `sift_remove` button. The form's `data` is then the query without the removed filters. |
| `max_filters` | `Meta.max_filters`, or 30 |
| `index` | `Meta.index` |
| `get_index()` | A class method returning `Meta.index`. Raises `ImproperlyConfigured` without one. |
| `apply_to(search=None)` | `search` with every search field applied. The default is `Meta.index.search()`. |
| `update_from(results)` | Lets each field reflect the results, such as facet choices and counts. Call it after the search runs. |
| `typed()` | The text of the search boxes, or `""` when the form is invalid |
| `search_values()` | The cleaned data, or `{}` for an unbound form |
| `selected(*, reset=RESET)` | The active filters, as a list of `Selected` |
| `clear_filters(*, reset=RESET)` | The query string with no filters. The search text and sort stay. |
| `query()` | The bound data as a mutable `QueryDict` |
| `params()` | A class method returning the form's fields as a `SearchParams` class |
| `describe()` | The fields as JSON, for JavaScript front ends. See below. |
| `facet_fields()` | The bound facet fields |
| `other_fields()` | The bound fields that aren't facets, search boxes or sorts |

`selected()` and `clear_filters()` leave out the query keys in `reset`, so paging starts over when a filter goes.

`describe()` returns a dict by field name. Each entry has a `label` and a `kind`:

| `kind` | Field | Other keys |
|---|---|---|
| `query` | `QueryField` | `value` |
| `facet` | `FacetField` | `widget`, `options`, `searchable`. The values are in the results' facets. |
| `range` | `RangeField` | `names` (the two input names), `values` |
| `period` | `DateRangeField` | `names`, `values` |
| `sort` | `SortField` | `value`, and `choices`, each with `value` and `label` |
| `boolean` | Any `BooleanField` | `value` |
| `other` | Anything else | `value` |

### `Selected`

One active filter, as `selected()` returns it.

| Attribute | Meaning |
|---|---|
| `name` | The form field's name |
| `field` | The form field's label |
| `label` | The value as shown, such as `Blue`, or a range such as `10 – 50` |
| `remove` | The value of a `sift_remove` button that drops it: `name=key` for a facet value, `name` for a range |
| `params` | The query string without it, starting with `?` |

### Constants

| Name | Value | Meaning |
|---|---|---|
| `REMOVE` | `"sift_remove"` | The name of a submit button that drops filters. Its value is `name=key` for one value, `name` for a whole filter, or `CLEAR`. |
| `CLEAR` | `"*"` | A `sift_remove` value that drops every filter |
| `RESET` | `("page", "cursor")` | The query keys dropped when a filter is removed |
| `MAX_FILTERS` | `30` | The default `Meta.max_filters` |

## Form fields

Each field wraps a parameter from `python_sift.params`, which converts, validates and applies its value. Each takes `param=` to use an existing parameter instead of building one, and Django's usual field arguments such as `label`. Fields default to `required=False`. See the [SearchParams reference](../search-params.md) for the parameters.

### `QueryField`

`QueryField(*, fields=None, autocomplete_url=None, syntax=False, profile=None, prefix_last=True, min_prefix_length=1, extract=None, param=None, **kwargs)`

A search input. It wraps `Query`.

| Option | Default | Meaning |
|---|---|---|
| `fields` | `None` | Fields or field boosts to match the text in. `None` means every searchable field. |
| `profile` | `None` | The [search profile](../../guides/relevance.md#search-profiles) to read the text with. Can't be combined with `fields`. |
| `syntax` | `False` | Read quoted phrases, `-exclusions` and `or` |
| `prefix_last` | `True` | Also match the last word as the start of a word, so "trai" finds "train". Whole words rank first. `False` matches whole words only. The search console can change it per page. |
| `min_prefix_length` | `1` | Shorter words still match whole, without prefix expansion. |
| `extract` | `None` | A [QueryFilters dictionary](../../guides/searching.md#turning-phrases-into-filters) for applying filters from the typed text. |
| `autocomplete_url` | `None` | Rendered as `data-autocomplete-url`, with `autocomplete="off"`, for [sift.js](../../django/sift-js.md#autocomplete). May be lazy, as from `reverse_lazy()`. |
| `max_length` | `200` | The longest text accepted |

The widget is a `TextInput` with `type="search"`.

### `FacetField`

`FacetField(field=None, *, multi=True, size=10, labels=None, show_counts=True, max_selected=20, widget_options=None, hide_empty=True, param=None, **kwargs)`

A facet. It wraps `Facet`, or `Buckets` when given `param=sift.params.Buckets(...)`. Its choices come from the results in `update_from()`. Submitted values are converted to the field's type.

| Option | Default | Meaning |
|---|---|---|
| `field` | | A filterable index field. Required without `param`. |
| `multi` | `True` | Let visitors tick several values |
| `size` | `10` | How many values the facet lists |
| `labels` | `None` | Display labels, as a dict or a callable |
| `show_counts` | `True` | Append each value's count to its label |
| `max_selected` | `20` | The most values one request may tick |
| `widget` | `"toggle"` for yes/no fields, else `"checkboxes"` | A [facet widget](#facet-widgets) by name, or a widget instance |
| `widget_options` | `None` | The widget's options. Invalid ones raise `ImproperlyConfigured`. |
| `hide_empty` | `True` | Don't render the facet when it has no values and nothing is ticked |

| Attribute or method | Meaning |
|---|---|
| `param` | The wrapped parameter |
| `buckets` | The raw `Bucket`s after the search |
| `ticked` | The keys of the values ticked in this request |
| `shown` | Whether the facet renders |
| `bucketed` | Whether the values are named ranges |
| `index_field` | The index field |
| `show(buckets)` | Offers `buckets` as the choices |
| `use_widget(name)` | Switches to the widget registered as `name` |
| `configure_widget(options, *, strict=True)` | Sets the widget's options |
| `label_for(bucket)` | A bucket's label, with its count when `show_counts` is on |

Render a facet with `{{ field.as_field_group }}`. The widget's template renders the whole facet, heading included.

### `RangeField`

`RangeField(field=None, *, param=None, **kwargs)`

Minimum and maximum inputs named `<name>_min` and `<name>_max`, for a number or date field. It wraps `Range`. The inputs are `number`, `date` or `datetime-local` inputs, after the field's type. Datetimes typed into a form are read in the current time zone. A field that isn't a number or date field raises `ImproperlyConfigured`.

### `DateRangeField`

`DateRangeField(field=None, *, relation="covers", param=None, **kwargs)`

First and last day inputs named `<name>_from` and `<name>_to`, for a [period field](../../guides/nested-fields.md#periods-availability-and-date-spans). It wraps `DateRange`. `relation` is `"covers"`, `"overlaps"` or `"within"`. The inputs are `date` inputs, or `datetime-local` for a datetime period.

### `SortField`

`SortField(options=None, *, param=None, **kwargs)`

A select of sort orders. It wraps `Sort`. `options` maps each key to `(label, sort)` or `(label, [sorts])`. The first option is the default.

### `BoundsField`

The base class of `RangeField` and `DateRangeField`: a `MultiValueField` of two inputs, either of which may be empty. `suffixes` holds the two query key suffixes, and `kind` the `describe()` kind. `keys(name)` returns the query keys for the field named `name`.

### `RangeWidget`

`RangeWidget(input_type="text", ends=None)`

The two inputs of a `BoundsField`. `ends` is a sequence of `(suffix, description, placeholder)`, one per input. Each input gets an `aria-label` of the field's label and its end, such as "Price, minimum".

### `SearchInput`

A mixin for form fields that take part in a search. Mix it into any Django field and override these methods:

| Method | Meaning |
|---|---|
| `apply(search, value)` | Returns `search` with the field's cleaned `value` applied. The default returns `search`. |
| `update_from(results, value)` | Adjusts the field after the search ran. The default does nothing. |

## Generating forms

| Function | Returns |
|---|---|
| `searchform_factory(index, *, facets=None, ranges=None, sorts=None, buckets=None, form=SearchForm)` | A form named `<Index>SearchForm` generated from the index's fields, as `SearchParams.for_index()` generates parameters. `form` is the base class. |
| `form_for(definition, *, form=SearchForm)` | A form named `<Definition>Form` with a field per parameter of a `SearchParams` class. Paging parameters are left out, because views page. |
| `formfield_for(param)` | The form field for one parameter, or `None` for `Page`, `Cursor` and other parameters without one |

A generated field's label is the parameter's `help` when it's shorter than 40 characters.

`django_sift.forms.managed` holds the admin's adjustments to manageable forms. `managed.default_form(index)` returns the index's default form. Views with an `index` and no `form_class` use it. `managed.forms_for(index)` lists the forms the admin can adjust for an index.

## Facet widgets

`django_sift.widgets` holds the widgets that show a facet's values. Each is a Django widget with a template for the whole facet.

| Name | Class | For | Options |
|---|---|---|---|
| `"checkboxes"` | `Checkboxes` | Any facet | `visible` (1 to 100): values shown before "Show more". Empty shows all. `search`: a search box over the values, `"auto"` (the default), `"always"` or `"never"`. |
| `"toggle"` | `Toggle` | Yes/no fields | None |
| `"stars"` | `Stars` | Number fields shown as buckets | `out_of` (1 to 10): how many stars a rating is out of. The default is 5. |
| `"dropdown"` | `Dropdown` | Any facet. One value at a time. | None |

With `search="auto"`, the box shows when the facet lists as many values as its `size` allows. Facets of named ranges have no search box.

`register(widget)` makes a widget class choosable by name, in code and in the search console. It returns the class, so it works as a decorator. The class must implement the `FacetWidget` protocol:

| Member | Meaning |
|---|---|
| `name` | The name it's registered and chosen by |
| `title`, `description` | Shown in the search console |
| `field_template` | The template of the whole facet |
| `option_template` | The template of one value, also used for values a search box finds. `None` when values can't be added. |
| `shows` | The look kinds shown beside each label, such as `"colour"` |
| `options_form` | A Django form that checks the widget's options, or `None` |
| `searchable` | Whether the facet currently shows a search box |
| `fits(source, *, bucketed)` | A class method: whether the widget can show a facet of the index field `source` |
| `facet_choices(field, buckets)` | The `(value, label)` choices for the buckets |
| `chip(field, value)` | How a selected value reads among the active filters, or `None` for the field's label alone |
| `configure(options)` | Takes the cleaned options |
| `configured` | The options as set, for `describe()` |

`Checkboxes` and `Dropdown` are good classes to start from.

## Views

| View | Responds with |
|---|---|
| `SearchView`, `AsyncSearchView` | A rendered template |
| `SearchJsonView`, `AsyncSearchJsonView` | JSON |
| `AutocompleteView`, `AsyncAutocompleteView` | The list under a search box, as HTML or JSON |
| `FacetValuesView`, `AsyncFacetValuesView` | The values of one facet that match some text, as JSON |

The `Async` variants await the search. They have the same attributes and methods.

`SearchView` and `SearchJsonView` combine `SearchMixin`, `FacetValuesMixin` and `ClickMixin`. `FacetValuesView` uses `FacetValuesMixin` alone.

### `SearchMixin`

Search handling shared by the HTML and JSON views. It builds on Django's `FormMixin`, so `form_class`, `initial`, `prefix`, `get_form_class()`, `get_initial()` and `get_prefix()` work as usual.

| Attribute | Default | Meaning |
|---|---|---|
| `form_class` | `None` | The search form |
| `index` | `None` | Used without a `form_class`. The view then uses the index's default form. |
| `paginate_by` | `20` | Hits per page |
| `paginator_class` | `Paginator` | The Django paginator class |
| `page_kwarg` | `"page"` | The query key of the page number |
| `max_results` | `10_000` | How deep paging may go, as (page − 1) × page size. A deeper page is a 404. |
| `load_objects` | `False` | Load model instances into `object_list` |
| `using` | `None` | A backend alias to use instead of the index's first |
| `follow_redirects` | `True` | Follow redirects set by [curations](../../guides/relevance.md#curations). Only searches with text and no filters are redirected. |
| `form_context` | `{}` | Context added to every form of the view |
| `noindex_filtered` | `True` | Send `X-Robots-Tag: noindex` on pages with an active filter |
| `send_search_signals` | `True` | Send the [signals](../../django/analytics.md#signals) for the view's searches and beacons. With `False`, the view sends no `search_performed`, `result_clicked` or `conversion_recorded`, and answers beacons without acting on them. |
| `filterset_class` | `None` | A [django-filter](../../django/drf-and-django-filter.md#django-filter) filterset class, applied after the form |
| `filterset` | `None` | The filterset of the current request, once the search is built |
| `search_throttle_scope` | `"search"` | The [rate limit](../../django/security.md#rate-limiting) to count against. `None` exempts the view. |
| `throttle_json` | `False` | Answer a throttled request with JSON instead of plain text. `True` on the JSON views. |

| Method | Meaning |
|---|---|
| `get_base_search()` | The search before the form applies. Override it to scope searches for the request. |
| `get_index()` | `index`, or the form class's `Meta.index` |
| `get_form_class()` | `form_class`, or the index's default form |
| `get_form_kwargs()` | Binds the form to `request.GET` and passes `context` |
| `get_form_context()` | The URL's keyword arguments merged with `form_context` |
| `get_form(form_class=None)` | The bound form. Raises `ImproperlyConfigured` if it isn't a `SearchForm`. |
| `build_search(form)` | The base search with the form and the filterset applied, unpaged |
| `get_search(form)` | `build_search(form)`, paged. Override it to add highlighting or other options. |
| `get_paginate_by(queryset=None)` | `paginate_by` |
| `get_page_number()` | The requested page. An invalid or too deep page is a 404. |
| `get_filterset(search)` | The `filterset_class` over `search`, or `None` |
| `get_paginator(count, per_page)` | A paginator over the total |
| `check_page(results)` | Raises 404 for a page past the last one |
| `after_search(form, results)` | Sends `search_performed`, unless `send_search_signals` is `False`, and returns a "did you mean" suggestion when nothing was found. `aafter_search()` is the async version. |
| `get_search_context(form, results, objects, suggestion=None)` | The template context. It calls `get_context_data()`. |
| `early_response(form)` | A response that isn't a page of results, such as a redirect, or `None`. `aearly_response()` is the async version. |
| `redirect_to(url)` | The response for a search a curation redirects |
| `render_results(form, results, objects, suggestion)` | The response for a search that ran. `SearchView` renders a template, `SearchJsonView` returns JSON. |

### Fallback searches

`SearchView`, `SearchJsonView`, their async versions and DRF's `SearchAPIView` can try other queries when a typed search has exactly zero matches. Set `fallback_spelling = True` to try a verified correction first. Override `get_fallbacks(form)` to return further query nodes in the order to try them. Both are off by default.

```python
from django_sift.forms import QueryField, SearchForm
from django_sift.views import SearchView
from python_sift import Match

from .indexes import ArticleIndex


class ArticleSearchForm(SearchForm):
    q = QueryField(syntax=True)

    class Meta:
        index = ArticleIndex


class ArticleSearch(SearchView):
    form_class = ArticleSearchForm
    template_name = "articles/search.html"
    fallback_spelling = True

    def get_fallbacks(self, form):
        return {
            "any_word": Match(form.typed(), fields=(ArticleIndex.title.boosted(1),))
        }
```

The form keeps the visitor's text, filters and facet selections. When a fallback wins, the template context and JSON include `fallback` (the name you gave it, or `"spelling"`) and `corrected_query` (the spelling correction, otherwise null). Show the correction alongside the results. Analytics records the original input as a miss, so rescued typos don't become successful search suggestions.

Later pages, cursors and facet lookups repeat the choice on page one before continuing the winning search. This costs an extra search per attempt and can change if the index changes. Snapshot searches skip fallbacks. Keep alternatives scoped to fields the visitor may search.

### `FacetValuesMixin`

Answers requests such as `?sift_facet=brand&sift_facet_q=ad`, plus the page's own parameters, with the values of one facet that have a word starting with the text. The values are counted among the page's current matches. The facet's own ticks don't narrow them. The response is `{"facet": name, "values": [...]}`, each value with `value`, `key`, `label`, `count` and `selected`, and `html` when the widget has an option template. A name that isn't a `FacetField` of the form, or a facet of named ranges, is a 400 response.

| Attribute | Default | Meaning |
|---|---|---|
| `facet_param` | `"sift_facet"` | The query key naming the facet |
| `facet_query_param` | `"sift_facet_q"` | The query key of the text |
| `facet_values_max_length` | `100` | Longer text is a 400 response |
| `facet_values_limit` | `10` | The most values returned |
| `facet_values_throttle_scope` | `"autocomplete"` | The rate limit these requests count against |

| Method | Meaning |
|---|---|
| `facet_values(form)` | The JSON response when the request asks for facet values, else `None`. `afacet_values()` is the async version. |
| `get_facet_values_json(form, name, field, buckets)` | The JSON data of the response |
| `facet_values_error(message)` | The 400 response |

### `ClickMixin`

Accepts the click and settled beacons that [sift.js](../../django/sift-js.md#click-and-conversion-tracking) posts to the search view. Each beacon sends a [signal](../../django/analytics.md#signals). Beacons are exempt from CSRF checks. Any other POST is checked as usual and, without a `post()` of your own, refused with 405.

| Attribute | Default | Meaning |
|---|---|---|
| `beacon_fields` | `("sift_click", "sift_settled")` | The POST fields that mark a beacon |
| `conversion_kinds` | `("add_to_cart",)` | The conversion kinds a `data-sift-convert` button may report. Others are ignored. |

| Beacon field | Signal |
|---|---|
| `sift_click` (position, from 1 to 1000) and `sift_hit` (document id) | `result_clicked` |
| `sift_convert` (kind) as well | `conversion_recorded` with `reported=False`, for kinds in `conversion_kinds` |
| `sift_settled` | `search_performed`, for a search typed into a live search box |

Click beacons count against the `click` rate limit. Settled beacons count as searches. A view with `send_search_signals = False` answers every beacon with 204 and sends no signal.

### `SearchView`

Renders `template_name` with this context:

| Variable | Contents |
|---|---|
| `form` | The bound search form |
| `results` | The `Results` |
| `hits` | The hits on this page |
| `page_obj` | A Django `Page`. Its `object_list` is `object_list` when objects are loaded, else the hits. |
| `paginator`, `is_paginated` | Django's pagination objects. The paginator counts at most `max_results` hits. |
| `suggestion` | A "did you mean" `Suggestion`, or `None`. It's only looked up when nothing was found. |
| `filterset` | The filterset, or `None` |
| `object_list` | The model instances in hit order. Only with `load_objects = True`. |

### `SearchJsonView`

| Attribute | Default | Meaning |
|---|---|---|
| `document_fields` | `None` | The document fields to publish, or `"__all__"`. Required: `None` raises `ImproperlyConfigured`. With a list, only those fields are fetched. |
| `cursor_kwarg` | `"cursor"` | The query key for keyset paging. An invalid cursor is a 404. |

| Method | Meaning |
|---|---|
| `get_document_fields()` | The fields to publish, or `None` for all |
| `get_json(form, results, suggestion=None)` | The response data |

The response holds `total`, `total_is_exact`, `page`, `page_size`, `num_pages`, `hits`, `facets` (keyed by form field name, with labels and looks), `stats`, `next_cursor`, `suggestion`, `errors` (the form's and the filterset's), `form` (from `describe()`), `selected` (each with `name`, `field`, `label`, `remove` and `params`) and `clear` (`remove` and `params`). A search a curation redirects answers `{"redirect": url}`.

### `FacetValuesView`

`FacetValuesMixin` at a URL of its own. Give it the page's `form_class`. A request without a valid `sift_facet` is a 400 response. Its `search_throttle_scope` is `"autocomplete"`.

### `AutocompleteView`

Answers `GET ?q=...` with the list under a search box: the searches and items the form's suggestions say (`Meta.suggestions`, with the search console's changes). A request preferring `text/html` gets `template_name` rendered with `dropdown`; others get JSON with `query`, `searches`, `items_label` and `items`. Items are found with `sift.Autocomplete`: every word must match, the last one as a prefix. See [Search suggestions](../../django/search-suggestions.md).

| Attribute | Default | Meaning |
|---|---|---|
| `form_class` | `None` | The form whose suggestions to show |
| `index` | `None` | Without a `form_class`, the index whose default form to use |
| `template_name` | `"sift/suggestions/dropdown.html"` | The template for HTML answers |
| `query_param` | `"q"` | The query key |
| `min_length` | `2` | Shorter text gets an empty list |
| `max_length` | `100` | Longer text is a 400 response |
| `searches_timeout` | `60` | Seconds suggested searches are kept in Django's cache |
| `using` | `None` | A backend alias to use instead of the index's first |
| `search_throttle_scope` | `"autocomplete"` | The rate limit to count against |

| Method | Meaning |
|---|---|
| `get_form_class()` | `form_class`, or the index's default form |
| `get_suggestions()` | What the list shows, a `Suggestions` |
| `get_base_search()` | The search items come from. Override it to scope them for the request. |
| `get_search(text, suggestions)` | The search for the items |
| `get_item_url(hit)` | Where choosing an item goes, or `""` to search for its title |
| `get_text(request)` | The text, or a 400 response when it's too long |
| `get_dropdown(text, suggestions, searches, results)` | The list, a `Dropdown` |
| `render_dropdown(request, dropdown)` | The response, HTML or JSON |
| `suggested_searches(text, limit)` | The suggested search texts, cached. `asuggested_searches()` is the async version. |

`AsyncAutocompleteView` finds the searches and the items at the same time.

## See also

- [Search pages](../../django/search-pages.md)
- [sift.js API](sift-js.md)
- [SearchParams](../search-params.md)
- [Security in Django](../../django/security.md)
