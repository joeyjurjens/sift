# Security in Django

[Security and limits](../security.md) covers what applies everywhere: what request input can reach, safe output and limits. This page covers what django-sift adds.

## Per-user restrictions: `Index.restrict()`

Every request-driven search in django-sift goes through `Index.restrict(search, request)`. That covers the search and JSON views, both autocomplete views, `SearchAPIView`, `SearchFilter` and `SearchFilterSet`. One override keeps documents from users who mustn't see them, on every endpoint, including the autocomplete you forgot about:

```python
class ArticleIndex(sift.ModelIndex):
    @classmethod
    def restrict(cls, search, request):
        if request.user.is_staff:
            return search
        return search.filter(ArticleIndex.published == True)
```

- **Facets** are counted within the restriction.
- **Permissions kept in other tables** (teams, shares, object permissions): filter with a queryset, `search.filter(sift.in_queryset(readable_articles))`. On the PostgreSQL and SQLite backends it runs as a subquery in the same SQL; on search engines as the readable objects' ids, up to `SEARCH_QUERYSET_LIMIT`. See [querysets in a search](database-backends.md#using-querysets-in-a-search). When a user can read more than that, index what the restriction needs, e.g. a list of team ids.
- **Cached results** are kept apart, because the restriction is part of the cache key.
- **Per-view scoping** (a site, a section) goes in a view's `get_base_search()`, which calls `restrict()` first.
- **The admin sandbox** doesn't apply restrictions.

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
