---
title: Security and limits
description: Scope searches per user, limit what request input can do, rate-limit search endpoints, and publish only the fields you choose.
---

Request input can only do what your index and your declared parameters allow. Your job is to scope each search for the user, and to publish only the fields you mean to.

## Scope searches per user

Nothing in an index is reachable until you mount a view for it. Decide what a user may find in that view, as you would with Django's `get_queryset()`. Every django-sift view builds its search in `get_base_search()`, before the form applies:

```python
import django_sift as sift
from django_sift.views import AutocompleteView, SearchJsonView, SearchView


class PublishedOnly:
    """Visitors see published articles; staff see everything."""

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

- `get_base_search()` takes no arguments on every view: search pages, JSON, autocomplete, facet values and `SearchAPIView`. One mixin scopes them all.
- Give the scope to every endpoint that searches. A page's facet search box runs through the page itself, so it's covered.
- Facets are counted within the scope, and cached results are kept apart, because the filter is part of the cache key.
- DRF's `SearchFilter` on a model viewset keeps only hits in the viewset's queryset, so the viewset's `get_queryset()` scopes it.
- The search console searches unscoped. It's for admins, behind its own permissions.

Without Django, start from a scoped search and let the parameters narrow it further:

```python
def scoped_for(request):
    search = ArticleIndex.search()
    if is_staff(request):
        return search
    return search.filter(ArticleIndex.status == "published")


results = ArticleSearch.parse(request.args).search(scoped_for(request)).execute()
```

### Permissions in other tables

When access is decided by data the index doesn't hold (teams, shares, object permissions), filter with a queryset:

```python
class TeamArticles:
    def get_base_search(self):
        readable = Article.objects.filter(team__members=self.request.user)
        return super().get_base_search().filter(sift.in_queryset(readable))
```

`sift.in_queryset()` takes any queryset: joins, subqueries, a manager's `published()`, Wagtail's `live().descendant_of(blog)`. It narrows hits, totals, facets and cursors like any filter, and combines with `&`, `|`, `~` and `exclude()`.

| Backend | How it runs |
|---|---|
| PostgreSQL, SQLite (Django) | A subquery in the same SQL, `doc_id IN (SELECT ...)`. Nothing is loaded into Python. The queryset must be on the search table's database. |
| Search engines | The queryset's primary keys are read first, in one query, and sent as an id filter. Up to `SEARCH_QUERYSET_LIMIT` (10,000); more raises `django_sift.orm.TooManyObjects`. These searches aren't cached. |

When a user can read more than that on a search engine, index what the scope needs, such as a list of team ids, and filter on it.

It relies on document ids being primary keys, as `ModelIndex` makes them.

## What request input can reach

- **Only declared parameters.** `SearchParams`, forms, views and the DRF view read only the parameters you declare. There's no generic `?field__lookup=` passthrough.
- **Typed values.** Values are converted to each field's type, and invalid ones are errors. Numbers must be storable everywhere (64-bit integers, finite floats, decimals within 10^±38), and long values are refused, so input can't make a backend overflow.
- **No query syntax injection.** The database backends pass every value as a SQL parameter, and field names are checked against the index. Search engines get structured JSON, never query strings. Text is split into words before FTS5 or `tsquery` see it.
- **Keyword lookups** (`.filter(**kwargs)`, `sift.Q`) only accept fields declared on the index, for what they're declared for. Still, don't build them from arbitrary request keys.

Keep these to code, never to request input: `.native()` hooks, engine query nodes such as `RawQuery`, `.using()` with a user-chosen alias, and index or field names.

## Limits

| Limit | Default | Where to change it |
|---|---|---|
| Query length | 200 characters | `params.Query(max_length=...)`, `QueryField(max_length=...)` |
| Values ticked per facet | 20 | `params.Facet(max_selected=...)`, `FacetField(max_selected=...)` |
| Filter values per request | 30 | The form's `Meta.max_filters` |
| Paging depth (page × size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views |
| Page size | the view's | `params.Page(max_size=...)`; DRF: `max_page_size` |
| Hits `SearchFilter` considers | 1,000 | `search_max_results` |
| Engine result window | 10,000 on Elasticsearch and OpenSearch, 1,000 on Meilisearch | The engine's settings; deeper pages raise `UnsupportedFeature` before the request |

## Rate limiting

Search requests cost more than most pages, and autocomplete fires on every keystroke. Limit them per client:

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

| Key | Default | Meaning |
|---|---|---|
| `search` | none | For `SearchView`, `SearchJsonView` and `SearchAPIView` |
| `autocomplete` | none | For the autocomplete views and facet search boxes |
| `click` | none | For click beacons ([analytics](analytics.md#clicks)) |
| `cache` | `"default"` | The `CACHES` entry that keeps the counts. Use a shared one (Redis, Memcached) with several processes. |
| `client` | user id, or `REMOTE_ADDR` | Dotted path to a `function(request) -> str` that identifies the client |

Over the limit, views answer 429 with `Retry-After`. `SearchAPIView` adds `SearchRateThrottle` to DRF's throttles. On a view, `search_throttle_scope = "other"` uses another rate, and `None` exempts it.

Rate limiting is off until configured. Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address for every visitor, so set `client` to a function that reads the address your proxy sets. Only trust headers your proxy controls:

```python
def client_address(request):
    return request.headers.get("X-Real-IP", request.META["REMOTE_ADDR"])
```

## Output

- **Highlights are safe HTML.** The text is HTML-escaped first, then `<mark>` tags are added, whatever the indexed text contains. Render them with `|safe`.
- **JSON publishes only fields you name.** `results.to_json(fields)`, `SearchParams.to_json(results, fields=...)`, `document_fields` on the JSON and DRF views, or a serializer. Nothing is published by default.

## Cursors

Cursors are opaque to clients, and their values are type-checked before any backend sees them. django-sift signs them with a key derived from `SECRET_KEY`, so only cursors your site issued are accepted. Rotating `SECRET_KEY` makes outstanding cursors fail with a 404. Without Django, call `python_sift.query.cursor.set_secret(key)` at startup.

## Admin permissions

The console's **Search preview** shows every stored field of every document, so it needs its own permission, `django_sift.use_search_preview`. Viewing index status doesn't grant it. See [Search console](search-console.md#permissions).

## Next

- [Search pages](search-pages.md)
- [Search APIs](apis.md)
- [Customer catalogs](customer-data.md)
