---
title: Search APIs
description: Turn request parameters into a search with SearchParams, and serve it from FastAPI, Flask or any other framework.
---

This page covers search endpoints that answer with data rather than HTML. `SearchParams` works in any Python web framework. In Django, search forms are built on the same parameters, and django-sift adds Django REST Framework and django-filter support. See [DRF and django-filter](../django/drf-and-django-filter.md).

## Declaring parameters

`sift.SearchParams` declares the parameters a search endpoint accepts. It reads only those parameters from the request, converts each value to its field's type, and enforces limits on length and count. It works with any object that has a `getlist()` method, such as the query parameters of Django, Flask or Starlette, and with a plain dict.

Declare the parameters as a class:

```python
import python_sift as sift


class ArticleSearch(sift.SearchParams):
    q = sift.params.Query()
    section = sift.params.Facet(ArticleIndex.section, labels={"tech": "Technology"})
    published = sift.params.Range(ArticleIndex.published_at)
    sort = sift.params.Sort(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )
    page = sift.params.Page(size=20, size_param="size", max_size=100)

    class Meta:
        index = ArticleIndex
```

The `published` range reads `published_min` and `published_max`. A date or datetime without a time zone, such as `published_min=2025-01-01`, is read as UTC.

In a view, parse the request, run the search, and return the JSON. This example uses FastAPI:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

import python_sift as sift


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await sift.search_backends.aclose_all()


app = FastAPI(lifespan=lifespan)


@app.get("/search")
async def search(request: Request):
    parsed = ArticleSearch.parse(request.query_params)
    results = await parsed.search().aexecute()
    return await parsed.ato_json(results, fields=["title", "section"])
```

`to_json()` returns the hits, the total, paging, the facets with their labels, the errors, and a "did you mean" suggestion when nothing was found. sift asks the engine for a correction, then checks that it finds a hit with the same filters. Async code should use `ato_json()`, which awaits both steps. You must name the document fields to publish in `fields`. Nothing else from the documents is sent.

Backends open their connections on first use. `search_backends.aclose_all()` closes them, including the async clients of the running event loop. Call it when the application shuts down, as the lifespan above does.

The same endpoint in Flask:

```python
from flask import Flask, request

app = Flask(__name__)


@app.get("/search")
def search():
    parsed = ArticleSearch.parse(request.args)
    results = parsed.search().execute()
    return parsed.to_json(results, fields=["title", "section"])
```

To narrow the search for the current user, pass a scoped search to `parsed.search()`. The parameters then narrow it further:

```python
results = parsed.search(scoped_for(request)).execute()
```

See [Scoping searches](security.md#scoping-searches).

### Parameters

Every parameter class lives in `sift.params`. The [SearchParams reference](../reference/search-params.md) lists their options in full.

| Parameter | Query keys | Applies |
|---|---|---|
| `Query(fields=..., max_length=200, syntax=False, profile=None)` | `name` | A text search |
| `Facet(field, multi=True, size=10, max_selected=20, labels=...)` | `name`, repeated | A terms facet, with those values selected |
| `Range(field)` | `name_min`, `name_max` | `field.range(min, max)` |
| `Buckets(field, [("Under 50", None, 50), ...], multi=True)` | `name`, repeated | A range facet with the picked ranges selected |
| `DateRange(field, relation="covers")` | `name_from`, `name_to` | A [period](nested-fields.md#periods-availability-and-date-spans) filter |
| `Sort({key: (label, sort)})` | `name` | `order_by(...)`. The first option is the default. |
| `Page(size=20, size_param=None, max_size=100, max_results=10_000)` | `name`, and `size_param` if set | `page(number, size=...)` |
| `Cursor(size=20, snapshot=None)` | `name` | Cursor paging |

A `Buckets` value is the range's bounds, such as `..50`, `50..100` or `4..`. Dates are written the same way, as in `2026-01-01..`. The URLs stay readable, and they keep working when you rename a bucket.

`Page` stops at `max_results` (page × page size), so a request can't make the backend scan arbitrarily deep. Use `Cursor` for deep paging. `Cursor` needs a secret to sign cursors with. Call `python_sift.query.cursor.set_secret(key)` at startup, or the parameter raises `ConfigurationError`. `Cursor(snapshot=60)` pages over a [snapshot](searching.md#snapshots) kept open for 60 seconds between pages. Each first page opens a snapshot, so rate-limit an endpoint that uses one.

### Invalid input

An invalid parameter is left out of the search, as if it wasn't given. The others still apply, so one bad filter doesn't break the page. A malformed or forged cursor is an invalid parameter too, so the search starts at the first page. A cursor made for another sort can only be found when the search is built, and `parsed.search()` raises `ParamError` for it. The problems are in `parsed.errors`, a dict of `ParamError` lists keyed by parameter name. Each error has a `code` and a message.

To answer with a 400 response instead, parse with `strict=True`. It raises `python_sift.exceptions.InvalidParams` when any parameter is invalid:

```python
from python_sift.exceptions import InvalidParams

try:
    parsed = ArticleSearch.parse(request.query_params, strict=True)
except InvalidParams as error:
    ...  # return a 400 with str(error)
```

### Generating parameters and documentation

`sift.SearchParams.for_index(ArticleIndex)` generates parameters from the index's fields. You get a text search, a facet for each facetable field, a range for each filterable number or date field, and a sort over the sortable fields. Pass `facets=`, `ranges=`, `sorts=` or `buckets=` to choose which, and `page=` to pass your own `Page`. When a field gets both a facet and a range, the range is named `<name>_range`, so it reads `<name>_range_min` and `<name>_range_max`.

`ArticleSearch.openapi()` returns an OpenAPI parameter object for each query key.

To add a [search box for a facet's values](facets.md#searching-within-a-facets-values), pass the matching values to the facet parameter's `describe_buckets()`. It returns them as labelled JSON:

```python
section = ArticleSearch.params["section"]
values = section.describe_buckets(search.facet_values(ArticleIndex.section, "te"))
```

## See also

- [SearchParams reference](../reference/search-params.md)
- [Security and limits](security.md)
- [DRF and django-filter](../django/drf-and-django-filter.md)
- [Search API reference](../reference/search-api.md)
