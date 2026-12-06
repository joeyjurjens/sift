# Security in Django

[Security and limits](../security.md) covers what applies everywhere: what request input can reach, safe output and limits. This page covers what django-sift adds.

## Per-user scoping: in your views

What a user may find is decided where the search is served, as with Django's `get_queryset()`: nothing of an index is reachable until you mount a view for it. Every django-sift view builds its search in `get_base_search()`, before the form applies; scope it there:

```python
import django_sift as sift
from django_sift.views import AutocompleteView, SearchJsonView, SearchView


class ArticleScope:
    """Visitors see published articles; staff see everything."""

    def get_base_search(self):
        search = super().get_base_search()
        if self.request.user.is_staff:
            return search
        return search.filter(ArticleIndex.published == True)


class ArticleSearch(ArticleScope, SearchView):
    form_class = ArticleSearchForm


class ArticleSearchJson(ArticleScope, SearchJsonView):
    form_class = ArticleSearchForm
    document_fields = ["title", "category"]


class ArticleSuggest(ArticleScope, AutocompleteView):
    index = ArticleIndex
```

`get_base_search()` takes no arguments on every view (search pages, JSON, autocomplete, `SearchAPIView`), so one mixin scopes them all; `self.get_index()` is the index searched.

- **Every endpoint that searches is a view you mount**, so give each the scope: the search page, its JSON twin, autocomplete, the DRF view. A mixin shares it; a page's facet value search runs through the page itself, so it's covered.
- **Facets** are counted within the scope, and **cached results** are kept apart, since the filter is part of the cache key.
- **Permissions kept in other tables** (teams, shares, object permissions): filter with a queryset, `search.filter(sift.in_queryset(readable_articles))`. On the PostgreSQL and SQLite backends it runs as a subquery in the same SQL; on search engines as the readable objects' ids, up to `SEARCH_QUERYSET_LIMIT`. See [querysets in a search](database-backends.md#using-querysets-in-a-search). When a user can read more than that, index what the scope needs, e.g. a list of team ids.
- **DRF's `SearchFilter`** on a model viewset keeps only hits in the view's queryset, so the viewset's `get_queryset()` scopes it, as for any DRF filter.
- **The console** (and the assistant's tools) search unscoped: they're for admins, behind their own permissions.

## Rate limiting: `SEARCH_THROTTLE`

Search requests cost more than most pages, and autocomplete fires on every keystroke. One setting limits them per client:

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

- **What it covers:** `SearchView`, `SearchJsonView`, `SearchAPIView` (`search`) and the autocomplete views (`autocomplete`). Over the limit, they answer 429 with `Retry-After`.
- **DRF:** `SearchAPIView` adds `SearchRateThrottle` to DRF's own throttles.
- **Clients** are told apart by user when logged in, otherwise by `REMOTE_ADDR`.
- **Shared counts.** Counts are kept in Django's cache (`"cache"`, default `"default"`); use a shared one (Redis, Memcached) when you run several processes.
- **Per view:** `search_throttle_scope = "other_key"` uses another rate, and `None` exempts the view.

**Off until configured.** Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address for every visitor, so a default limit would throttle the whole site as one client. Behind a proxy, set `"client"` to the dotted path of a function that returns the client address your proxy sets, and only trust headers your proxy controls:

```python
def client_address(request):
    return request.headers.get("X-Real-IP", request.META["REMOTE_ADDR"])
```

## Signed cursors

django-sift signs pagination cursors with a key derived from `SECRET_KEY`, so only cursors your site issued are accepted. Rotating `SECRET_KEY` invalidates outstanding cursors: those requests get a 404 instead of a page.

## Admin permissions

The admin's **Try a search** sandbox shows every stored field of every document, so it needs its own permission, `django_sift.use_sandbox`. Viewing index status (`view_indexjob`) doesn't grant it. See [Admin](admin.md#permissions).

## Published fields

The JSON views and `SearchAPIView` only publish the document fields you list in `document_fields`, or what your `serializer_class` outputs. Nothing is published by default.
