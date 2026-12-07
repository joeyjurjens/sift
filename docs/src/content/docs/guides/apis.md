---
title: Search APIs
description: Turn request parameters into a search in any Python framework, and serve search with Django REST Framework and django-filter.
---

This page covers search endpoints that answer with data rather than HTML. `SearchParams` works in any Python web framework. Django projects can also use django-sift's integrations with Django REST Framework and django-filter.

## Any framework: `SearchParams`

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

The `published` range reads `published_min` and `published_max`. A date or datetime without a time zone, such as `published_min=2025-01-01`, is read as UTC. Django search forms read it in the current time zone instead, as Django's own forms do.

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

`to_json()` returns the hits, the total, paging, the facets with their labels, the errors, and a "did you mean" suggestion when nothing was found. The suggestion costs an extra request to the engine, so async code should use `ato_json()`, which awaits it. You must name the document fields to publish in `fields`. Nothing else from the documents is sent.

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

See [Security](security.md#scope-searches-per-user).

### Parameters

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

`Page` stops at `max_results` (page × page size), so a request can't make the backend scan arbitrarily deep. Use `Cursor` for deep paging. `Cursor` needs a secret to sign cursors with. django-sift sets one from `SECRET_KEY`. Without Django, call `python_sift.query.cursor.set_secret(key)` at startup, or the parameter raises `ConfigurationError`. `Cursor(snapshot=60)` pages over a [snapshot](searching.md#snapshots) kept open for 60 seconds between pages. Each first page opens a snapshot, so rate-limit an endpoint that uses one.

The Django form fields wrap these parameters and share their names: `QueryField`, `FacetField`, `RangeField`, `DateRangeField` and `SortField`. See [Search pages](search-pages.md#form-fields).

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

`sift.SearchParams.for_index(ArticleIndex)` generates parameters from the index's fields. You get a text search, a facet for each facetable field, a range for each filterable number or date field, and a sort over the sortable fields. Pass `facets=`, `ranges=`, `sorts=` or `buckets=` to choose which.

`ArticleSearch.openapi()` returns an OpenAPI parameter object for each query key.

To add a [search box for a facet's values](facets.md#searching-within-a-facets-values), pass the matching values to the facet parameter's `describe_buckets()`. It returns them as labelled JSON:

```python
section = ArticleSearch.params["section"]
values = section.describe_buckets(search.facet_values(ArticleIndex.section, "te"))
```

### Sharing parameters with Django

Django search forms are built on the same parameters. A Django page and, for example, a FastAPI endpoint can share one definition:

```python
from django_sift.forms import form_for

ArticleSearchForm = form_for(ArticleSearch)
```

## Django REST Framework

Install the extra:

```bash
pip install "django-sift[drf]"
```

### A search endpoint

`SearchAPIView` serves a search form as an API endpoint. It's a DRF `GenericAPIView`, so it uses DRF's pagination, throttling, schema generation and browsable API.

```python
from django_sift.contrib.drf import SearchAPIView, SearchPagination


class ArticleSearchPagination(SearchPagination):
    page_size = 20
    page_size_query_param = "size"
    max_page_size = 100


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    pagination_class = ArticleSearchPagination
    document_fields = ["title", "section"]
```

`form_class` can be the same form your HTML search page uses. `SearchPagination` is a DRF `PageNumberPagination`, configured the same way. Its `max_results` attribute limits paging depth to 10,000 results by default.

The response follows DRF's page-number format, with the facets and a suggestion added:

```json
{
  "count": 42,
  "next": "https://example.com/api/search/?page=3",
  "previous": "https://example.com/api/search/?page=1",
  "results": [
    {"id": "7", "score": 3.2, "highlights": {}, "document": {"title": "...", "section": "tech"}}
  ],
  "facets": {
    "section": [{"value": "tech", "label": "Technology", "count": 12, "selected": true}]
  },
  "suggestion": null
}
```

Each result is a hit limited to `document_fields`. Set `document_fields` to a list of field names or to `"__all__"`. To serialize the model instances instead, set `serializer_class`. You must set one of the two, so nothing is published by default.

Invalid parameters are a 400 response with the form's errors. An invalid page number, or a page past the last one or past `max_results`, is a 404.

The view documents the form's fields as OpenAPI query parameters, and the browsable API shows the form in its filter panel.

Like the HTML views, the view is scoped with `get_base_search()`. See [Security](security.md#scope-searches-per-user).

`SearchAPIView` adds `SearchRateThrottle` to DRF's default throttles. It uses the `search` rate from `SEARCH_THROTTLE`, and does nothing until that's set. See [Rate limiting](security.md#rate-limiting).

A search that a [curation](relevance.md#curations) redirects answers `{"redirect": url}`. Set `follow_redirects = False` to return results instead.

The view also takes `filterset_class`, `using` (a backend alias) and `search_throttle_scope`.

### Cursor pagination

`SearchCursorPagination` pages with cursors instead of page numbers. The cost is the same at any depth, but it only goes forward:

```python
from django_sift.contrib.drf import SearchCursorPagination


class ArticleFeedAPI(SearchAPIView):
    form_class = ArticleSearchForm
    pagination_class = SearchCursorPagination
    document_fields = ["title", "section"]
```

The response has `count`, `next` (a link with a `cursor` parameter), `previous` (always `null`), `results` and `facets`. It takes `page_size`, `page_size_query_param`, `max_page_size` and `cursor_query_param` (default `"cursor"`).

### Adding search to a model viewset

`SearchFilter` is a DRF filter backend that adds a `?q=` search to an existing model viewset. It narrows the queryset to the search's hits, in relevance order:

```python
from rest_framework import viewsets

from django_sift.contrib.drf import SearchFilter


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex
```

`search_index` is the `ModelIndex` to search. `search_param` changes the parameter name from `q`.

`SearchFilter` looks at most at `search_max_results` hits, 1,000 by default. On Typesense the limit is 250, its largest page. A query longer than 200 characters is a 400 response. The viewset's `get_queryset()` still applies, so hits outside it are dropped.

## django-filter

Install the extra and add `"django_filters"` to `INSTALLED_APPS`:

```bash
pip install "django-sift[filters]"
```

A `SearchFilterSet` is a django-filter `FilterSet` that filters a search instead of a queryset. Its filters name index fields:

```python
from django_filters import filters

from django_sift.contrib.filters import SearchFilterSet


class ProductFilterSet(SearchFilterSet):
    min_rating = filters.NumberFilter(field_name="rating", lookup_expr="gte")
    price = filters.RangeFilter()
    ordering = filters.OrderingFilter(fields=["price", "rating"])

    class Meta:
        index = ProductIndex
        fields = {"brand": ["exact", "in"], "in_stock": ["exact"]}
```

`Meta.fields` generates filters from index fields, the same way `Meta.model` does for model fields.

The filterset's `search` attribute is the filtered search. Pass `search=` to start from a scoped search:

```python
search = ProductFilterSet(request.GET).search
search = ProductFilterSet(request.GET, search=scoped_search).search
```

Filters can use the search's own lookups: `exact`, `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull` and `startswith`. Other lookups, such as `icontains`, raise `FieldError`. Filters that build `Q` objects, such as `MultipleChoiceFilter`, are converted to search filters.

Invalid values become form errors and are left out, as with any `FilterSet`.

`SearchView`, `SearchJsonView` and `SearchAPIView` take a `filterset_class`, which is applied after the search form. In `SearchAPIView`, invalid filters are a 400 response. The demo shop's `/api/search/` endpoint combines a search form with a filterset (`demo/shop/filters.py`).

## See also

- [Search pages](search-pages.md)
- [Security and limits](security.md)
- [Search API reference](../reference/search-api.md)
