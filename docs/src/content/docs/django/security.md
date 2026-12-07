---
title: Security in Django
description: Scope every django-sift view per user, filter by permissions in other tables, rate-limit search endpoints and protect the console.
---

This page covers what django-sift adds to [Security and limits](../guides/security.md): scoping its views per user, filtering by a queryset, its limits, rate limiting and the console's permissions.

## Scope searches per user

Nothing in an index can be reached from the web until you add a view for it. In that view, decide what the user may find, as you would in a Django view's `get_queryset()`.

Every django-sift view builds its search in `get_base_search()`, before the form applies its fields. Override it in a mixin and use the mixin on each view:

```python title="blog/views.py"
from django_sift.views import AutocompleteView, SearchJsonView, SearchView

from .forms import ArticleSearchForm
from .sift import ArticleIndex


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

## Permissions in other tables

Sometimes access depends on data the index doesn't hold, such as teams, shares or object permissions. Filter with a queryset using `sift.in_queryset()`:

```python title="blog/views.py"
import django_sift as sift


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

## Limits

Search forms, views and the DRF views limit how much one request can ask for. Most limits come from the [search parameters](../guides/security.md#limits) the form fields wrap:

| Limit | Default | Where to change it |
|---|---|---|
| Query length | 200 characters | `params.Query(max_length=...)`, `QueryField(max_length=...)` |
| Values ticked per facet | 20 | `params.Facet(max_selected=...)`, `FacetField(max_selected=...)` |
| Filter values per request | 30 | The form's `Meta.max_filters` |
| Paging depth (page × size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views and on `SearchPagination` |
| Page size | The view's `paginate_by` | `params.Page(max_size=...)`, or `max_page_size` in DRF |
| Hits `SearchFilter` considers | 1,000 | `search_max_results` on the viewset |
| Autocomplete query length | 100 characters | `max_length` on `AutocompleteView` |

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
| `click` | None | The rate for click and conversion beacons. See [Analytics](../django/analytics.md#clicks). |
| `cache` | The [coordination cache](../reference/django/settings.md#search_coordination_cache) | The entry in `CACHES` that keeps the counts |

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

Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address for every visitor. All anonymous visitors would then share one limit, and the analytics app would see them as one visitor. Set [`SEARCH_CLIENT`](../reference/django/settings.md#search_client) to a function that reads the address your proxy sets:

```python title="myproject/clients.py"
from django_sift.clients import masked_ip


def client_address(request):
    return masked_ip(request.headers.get("X-Real-IP", request.META["REMOTE_ADDR"]))
```

```python
SEARCH_CLIENT = "myproject.clients.client_address"
```

`masked_ip()` cuts an IPv6 address to its /64 network. Your function replaces `default_client(request)`, which returns `"user:<pk>"` for a logged-in user and `"ip:<masked address>"` otherwise, so call it yourself if you want to keep telling users apart by id. `client_key(request)` returns the client as the throttle and analytics see it, and `client_digest(request, *parts)` a keyed hash of it, for cache keys that hold no addresses. Only trust a header that your proxy sets and overwrites. Clients can send any header they like.

## Cursors

django-sift signs cursors with a key derived from `SECRET_KEY`, so it only accepts cursors your site issued. Changing `SECRET_KEY` makes outstanding cursors fail with a 404 response.

## Admin permissions

The console's **Search preview** shows every stored field of every document. It needs its own permission, `django_sift.use_search_preview`, which the permission to view index status doesn't include. See [Search console](../django/search-console.md#permissions).

## See also

- [Security and limits](../guides/security.md)
- [Search pages](search-pages.md)
- [DRF and django-filter](drf-and-django-filter.md)
- [Settings](../reference/django/settings.md)
