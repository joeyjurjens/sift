---
title: Security and limits
description: Scope searches per user, limit what request input can do, and publish only the fields you choose.
---

Request input can only do what your index and your declared parameters allow. Two things remain your job. You decide what each user may find, and you decide which document fields to publish. This page covers both, along with the limits that search parameters apply. Django's views, rate limiting and admin permissions are covered in [Security in Django](../django/security.md).

## Scoping searches

Nothing in an index can be reached from the web until you add an endpoint for it. In each endpoint, decide what the user may find, and start every search from a search that is already limited to that.

With `SearchParams`, build the scoped search yourself and pass it to `search()`. The request's parameters then narrow it further:

```python
from myapp.search import ArticleIndex, ArticleSearch


def scoped_for(request):
    search = ArticleIndex.search()
    if is_staff(request):
        return search
    return search.filter(ArticleIndex.status == "published")


results = ArticleSearch.parse(request.args).search(scoped_for(request)).execute()
```

Apply the scope to every endpoint that searches the index, including autocomplete and facet value searches. Facet counts are computed within the scope. Cached results are kept apart per scope, because the filter is part of the cache key.

[Rewriters](relevance.md#writing-a-rewriter) apply to every search, so they can't scope a search to the user who is searching.

In Django, every view builds its search in `get_base_search()`, so one mixin scopes them all. See [Security in Django](../django/security.md).

## What request input can reach

`SearchParams` only reads the parameters you declare, and so do django-sift's forms and views. There is no generic `?field__lookup=` passthrough.

Values are converted to each field's type, and values that don't convert are errors. Numbers must fit every backend: 64-bit integers, finite floats, and decimals with an exponent within ±38. Overlong values are refused. Request input therefore can't make a backend overflow.

Values can't inject query syntax. The database backends pass every value as a SQL parameter and check field names against the index. Search engines receive structured JSON, never query strings. Text is split into words before SQLite FTS5 or PostgreSQL's `tsquery` sees it.

Keyword lookups, in `.filter(**kwargs)` and `sift.Q`, only accept fields declared on the index, and only for what each field is declared for. Even so, don't build them from arbitrary request keys.

Some things should only ever come from your code, never from request input:

- `.native()` hooks
- engine query nodes such as `RawQuery`
- `.using()` with an alias the user chose
- index and field names

## Limits

Search parameters limit how much one request can ask for:

| Limit | Default | Where to change it |
|---|---|---|
| Query length | 200 characters | `params.Query(max_length=...)` |
| Values ticked per facet | 20 | `params.Facet(max_selected=...)` |
| Paging depth (page × size) | 10,000 | `params.Page(max_results=...)` |
| Page size | 100 | `params.Page(max_size=...)` |

Engines also have a result window of their own. It's 10,000 on Elasticsearch and OpenSearch, set by the index's `max_result_window`. On Meilisearch it's 1,000, set by the backend's `max_total_hits` option. A page past the window raises `UnsupportedFeature` before the request is sent.

Search parameters don't limit how often a client can search. Rate-limit search endpoints in your framework, or in front of it with your proxy, load balancer or CDN.

## Output

Highlights are safe HTML. The text is HTML-escaped first, and then the `<mark>` tags are added, whatever the indexed text contains. You can render them as HTML without escaping them again.

JSON output only includes the document fields you name. That applies to `results.to_json(fields)` and `SearchParams.to_json(results, fields=...)`, and to django-sift's JSON views. Nothing is published by default.

## Cursors

Cursors are opaque to clients. Their values are type-checked before any backend sees them.

Call `python_sift.query.cursor.set_secret(key)` at startup to sign cursors, so sift only accepts cursors you issued. Until you do, a `Cursor` parameter of `SearchParams` raises `ConfigurationError`, because unsigned cursors would let a client choose the sort values sent to the engine. Changing the key makes outstanding cursors fail.

## See also

- [Search APIs](apis.md)
- [Customer catalogs](customer-data.md)
- [Security in Django](../django/security.md)
