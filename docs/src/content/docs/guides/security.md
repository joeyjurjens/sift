---
title: Security and limits
description: Scope searches per user, limit what request input can do, rate-limit search endpoints, and publish only the fields you choose.
---

Request input can only do what your index and your declared parameters allow. Two things remain your job. You decide what each user may find, and you decide which document fields to publish. This page covers both, along with the limits and rate limits django-sift applies to search requests.

## Scope searches per user

Nothing in an index can be reached from the web until you add a view for it. In that view, decide what the user may find, as you would in a Django view's `get_queryset()`.

Every django-sift view builds its search in `get_base_search()`, before the form applies its fields. Override it in a mixin and use the mixin on each view:

```python
import django_sift as sift
from django_sift.views import AutocompleteView, SearchJsonView, SearchView


class PublishedOnly:
    """Visitors see published articles. Staff see everything."""

    def get_base_search(self):
        search = super().get_base_search()
        if self.request.user.is_staff:
            return search
        return search.filter(ArticleIndex.status == "published")


class ArticleSearch(PublishedOnly, SearchView):
    form_class = ArticleSearchForm


class ArticleSearchJson(PublishedOnly, SearchJsonView):
    form_class = ArticleSearchForm
    document_fields = ["title", "section"]


class ArticleSuggest(PublishedOnly, AutocompleteView):
    index = ArticleIndex
    label_field = ArticleIndex.title
```

`get_base_search()` takes no arguments on every view: the search page, JSON, autocomplete and facet values views, and `SearchAPIView`. One mixin can therefore scope all of them.

Apply the scope to every endpoint that searches. A search page answers its own facet search boxes, so those are covered by the page's scope.

Facet counts are computed within the scope. Cached results are kept apart per scope, because the filter is part of the cache key.

DRF's `SearchFilter` on a model viewset only keeps hits that are in the viewset's queryset. The viewset's `get_queryset()` scopes it.

The search console searches without any scope. It's meant for admins, and it has [its own permissions](#admin-permissions).

### Without Django

With `SearchParams`, build the scoped search yourself and pass it to `search()`. The request's parameters then narrow it further:

```python
def scoped_for(request):
    search = ArticleIndex.search()
    if is_staff(request):
        return search
    return search.filter(ArticleIndex.status == "published")


results = ArticleSearch.parse(request.args).search(scoped_for(request)).execute()
```

### Permissions in other tables

Sometimes access depends on data the index doesn't hold, such as teams, shares or object permissions. Filter with a queryset using `sift.in_queryset()`:

```python
class TeamArticles:
    def get_base_search(self):
        readable = Article.objects.filter(team__members=self.request.user)
        return super().get_base_search().filter(sift.in_queryset(readable))
```

`sift.in_queryset()` takes any queryset. That includes joins, subqueries, a custom manager method such as `published()`, and Wagtail's `live().descendant_of(blog)`. It narrows hits, totals, facets and cursors like any other filter. It combines with `&`, `|`, `~` and `exclude()`.

How it runs depends on the backend:

| Backend | How it runs |
|---|---|
| PostgreSQL and SQLite (django-sift's backends) | As a subquery in the same SQL, `doc_id IN (SELECT ...)`. Nothing is loaded into Python. The queryset must use the same database as the search table. |
| Search engines | The queryset's primary keys are read first, in one query, and sent to the engine as an id filter. The limit is `SEARCH_QUERYSET_LIMIT` (10,000). A larger queryset raises `django_sift.orm.TooManyObjects`. These searches aren't cached. |

If a user can read more objects than the limit on a search engine, store what the scope needs in the index, such as a list of team ids, and filter on that field instead.

`in_queryset()` relies on document ids being primary keys, which is how `ModelIndex` sets them.

## What request input can reach

`SearchParams`, search forms, the views and the DRF view only read the parameters you declare. There is no generic `?field__lookup=` passthrough.

Values are converted to each field's type, and values that don't convert are errors. Numbers must fit every backend: 64-bit integers, finite floats, and decimals with an exponent within ±38. Overlong values are refused. Request input therefore can't make a backend overflow.

Values can't inject query syntax. The database backends pass every value as a SQL parameter and check field names against the index. Search engines receive structured JSON, never query strings. Text is split into words before SQLite FTS5 or PostgreSQL's `tsquery` sees it.

Keyword lookups, in `.filter(**kwargs)` and `sift.Q`, only accept fields declared on the index, and only for what each field is declared for. Even so, don't build them from arbitrary request keys.

Some things should only ever come from your code, never from request input:

- `.native()` hooks
- engine query nodes such as `RawQuery`
- `.using()` with an alias the user chose
- index and field names

## Limits

django-sift limits how much one request can ask for:

| Limit | Default | Where to change it |
|---|---|---|
| Query length | 200 characters | `params.Query(max_length=...)`, `QueryField(max_length=...)` |
| Values ticked per facet | 20 | `params.Facet(max_selected=...)`, `FacetField(max_selected=...)` |
| Filter values per request | 30 | The form's `Meta.max_filters` |
| Paging depth (page × size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views and on `SearchPagination` |
| Page size | The view's `paginate_by` | `params.Page(max_size=...)`, or `max_page_size` in DRF |
| Hits `SearchFilter` considers | 1,000 | `search_max_results` on the viewset |
| Autocomplete query length | 100 characters | `max_length` on `AutocompleteView` |

Engines also have a result window of their own. It's 10,000 on Elasticsearch and OpenSearch, set by the index's `max_result_window`. On Meilisearch it's 1,000, set by the backend's `max_total_hits` option. A page past the window raises `UnsupportedFeature` before the request is sent.

## Rate limiting

Search requests cost more than most pages, and autocomplete sends one on every keystroke. Set `SEARCH_THROTTLE` to limit them per client:

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

A rate is a number of requests per unit. The units are `s`, `min`, `h` and `day`, and the long forms `sec`, `m`, `hour` and `d` work too.

| Key | Default | Meaning |
|---|---|---|
| `search` | None | The rate for `SearchView` and `SearchJsonView`, and for the beacon sift.js sends when a live search settles |
| `autocomplete` | None | The rate for the autocomplete views, `FacetValuesView` and facet search boxes |
| `click` | None | The rate for click and conversion beacons. See [Analytics](analytics.md#clicks). |
| `cache` | The [coordination cache](../reference/settings.md#search_coordination_cache) | The entry in `CACHES` that keeps the counts |

Rate limiting is off until you configure it. A request over the limit gets a 429 response with a `Retry-After` header.

Set `search_throttle_scope` on a view to use another key of `SEARCH_THROTTLE`, or set it to `None` to exempt the view.

Requests are counted in fixed windows. With `"120/min"`, the window is a minute that starts on the minute. A client can send 120 requests at the end of one window and 120 more at the start of the next, so up to twice the rate can get through in a short time.

The counts must be kept in a cache that every process shares, such as Redis or Memcached. In Django's local-memory cache each process counts on its own, and a dummy cache counts nothing. `manage.py check` reports a dummy cache as an error and a local-memory cache as a warning.

This throttle limits each endpoint per client. It isn't meant to absorb floods of requests: do that in front of Django, with your proxy, load balancer or CDN. Use both: the proxy for volume, and sift's throttle for limits per endpoint.

### Django REST Framework

`SearchAPIView` uses DRF's own throttling, like any other DRF view, and ignores `SEARCH_THROTTLE`. Add `ScopedRateThrottle` to the view or to `DEFAULT_THROTTLE_CLASSES`, then give the view a scope and the scope a rate:

```python
REST_FRAMEWORK = {
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"search": "120/min"},
}


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    document_fields = ["title"]
    throttle_scope = "search"
```

DRF tells clients apart with its own `NUM_PROXIES` setting.

### Behind a proxy

Clients are told apart by their user id when they are logged in, and by `REMOTE_ADDR` otherwise. IPv6 addresses count per /64 network, because one machine can easily use many addresses within it.

Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address for every visitor. All anonymous visitors would then share one limit, and the analytics app would see them as one visitor. Set [`SEARCH_CLIENT`](../reference/settings.md#search_client) to a function that reads the address your proxy sets:

```python
# myproject/clients.py
from django_sift.clients import masked_ip


def client_address(request):
    return masked_ip(request.headers.get("X-Real-IP", request.META["REMOTE_ADDR"]))
```

```python
SEARCH_CLIENT = "myproject.clients.client_address"
```

`masked_ip()` cuts an IPv6 address to its /64 network. Only trust a header that your proxy sets and overwrites. Clients can send any header they like.

## Output

Highlights are safe HTML. The text is HTML-escaped first, and then the `<mark>` tags are added, whatever the indexed text contains. You can render highlights with `|safe`.

JSON output only includes the document fields you name. That applies to `results.to_json(fields)`, `SearchParams.to_json(results, fields=...)`, `document_fields` on the JSON, autocomplete and DRF views, and a DRF serializer. Nothing is published by default.

## Cursors

Cursors are opaque to clients. Their values are type-checked before any backend sees them.

django-sift signs cursors with a key derived from `SECRET_KEY`, so it only accepts cursors your site issued. Changing `SECRET_KEY` makes outstanding cursors fail with a 404 response.

Without Django, call `python_sift.query.cursor.set_secret(key)` at startup to sign cursors. Until you do, a `Cursor` parameter of `SearchParams` raises `ConfigurationError`, because unsigned cursors would let a client choose the sort values sent to the engine.

## Admin permissions

The console's **Search preview** shows every stored field of every document. It needs its own permission, `django_sift.use_search_preview`, which the permission to view index status doesn't include. See [Search console](search-console.md#permissions).

## See also

- [Search pages](search-pages.md)
- [Search APIs](apis.md)
- [Customer catalogs](customer-data.md)
