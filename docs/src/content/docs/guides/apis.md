---
title: Search APIs
description: Turn request parameters into a safe search in any framework, and serve search with Django REST Framework and django-filter.
---

## Any framework: `SearchParams`

`sift.SearchParams` declares what a search endpoint accepts. It reads only those parameters, converts each value to its field's type, and enforces limits. It works with Flask, FastAPI, Starlette, Django, or a plain dict:

```python
import python_sift as sift


class ArticleSearch(sift.SearchParams):
    q = sift.params.Query()
    section = sift.params.Facet(ArticleIndex.section, labels={"tech": "Technology"})
    published = sift.params.Range(
        ArticleIndex.published_at
    )  # published_min, published_max
    sort = sift.params.Sort(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )
    page = sift.params.Page(size=20, size_param="size", max_size=100)

    class Meta:
        index = ArticleIndex


@app.get("/search")  # FastAPI, Flask, ...
def search(request):
    parsed = ArticleSearch.parse(request.query_params)
    results = parsed.search().execute()
    return parsed.to_json(results, fields=["title", "section"])
```

`to_json()` returns the hits, total, paging, labelled facets, errors, and a "did you mean" when nothing was found. Name the document fields to publish; nothing else is sent.

Pass a scoped search to narrow it for the user first: `parsed.search(scoped_for(request))`. See [Security](security.md#scope-searches-per-user).

### Parameters

| Parameter | Query keys | Applies |
|---|---|---|
| `Query(fields=..., max_length=200, syntax=False, profile=None)` | `name` | A text search |
| `Facet(field, multi=True, size=10, max_selected=20, labels=...)` | `name`, repeated | A terms facet with those values selected |
| `Range(field)` | `name_min`, `name_max` | `field.range(min, max)` |
| `Buckets(field, [("Under 50", None, 50), ...], multi=True)` | `name`, repeated, as bounds: `..50`, `50..100`, `4..` | A range facet with the named ranges picked |
| `Period(field, relation="covers")` | `name_from`, `name_to` | A [period](nested-fields.md#periods-availability-and-date-spans) filter |
| `Sort({key: (label, sort)})` | `name` | `order_by(...)`. The first option is the default. |
| `Page(size=20, size_param=None, max_size=100, max_results=10_000)` | `name`, and `size_param` if set | `page(number, size=...)` |
| `Cursor(size=20, snapshot=None)` | `name` | Cursor paging. `snapshot=60` pages over a [snapshot](searching.md#snapshots) kept open 60 seconds. |

Each has a Django form field named after it: `QueryField`, `FacetField`, `RangeField`, `PeriodField`, `SortField`; see [Search pages](search-pages.md#form-fields).

### Invalid input

Invalid parameters land in `parsed.errors`, as `ParamError`s with a `code`, and are left out of the search. One bad filter never breaks the page. For a 400 response instead, use `parse(data, strict=True)`, which raises `InvalidParams`.

### More

- `sift.SearchParams.for_index(ArticleIndex)` generates parameters from the index's fields.
- `ArticleSearch.openapi()` returns OpenAPI parameter objects for every parameter.
- `Facet.describe_buckets(search.facet_values(field, text))` gives labelled JSON for a [facet search box](facets.md#searching-within-a-facets-values).

Django search forms are built on the same parameters, so a Django page and, say, a FastAPI endpoint can share one definition: `django_sift.forms.form_for(ArticleSearch)`.

## Django REST Framework

```bash
pip install "django-sift[drf]"
```

### A search endpoint

`SearchAPIView` serves a search form as an API, with DRF's pagination, throttling and schema:

```python
from django_sift.contrib.drf import SearchAPIView, SearchPagination


class ArticleSearchPagination(SearchPagination):  # a PageNumberPagination
    page_size = 20
    page_size_query_param = "size"
    max_page_size = 100


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm  # the same form as the HTML page
    pagination_class = ArticleSearchPagination
    document_fields = ["title", "section"]  # or serializer_class = ArticleSerializer
```

```json
{
  "count": 42,
  "next": "https://example.com/api/search/?page=3",
  "previous": "https://example.com/api/search/?page=1",
  "results": [{"id": "7", "score": 3.2, "highlights": {}, "document": {"title": "...", "section": "tech"}}],
  "facets": {"section": [{"value": "tech", "label": "Technology", "count": 12, "selected": true}]},
  "suggestion": null
}
```

- Results need `serializer_class` (model instances through your serializer) or `document_fields` (a list, or `"__all__"`). Nothing is published by default.
- Invalid parameters are a 400 with the form's errors. Invalid or too-deep pages are a 404.
- The form's fields are documented as OpenAPI query parameters, and the browsable API shows the form in its filter panel.
- `get_base_search()` scopes it, like the HTML views.
- `SearchRateThrottle` is added to DRF's own throttles; see [Rate limiting](security.md#rate-limiting).
- A search a curation redirects answers `{"redirect": url}`.

### Search an existing viewset

`SearchFilter` adds `?q=` to a model viewset. It narrows the queryset to the search's hits, in relevance order:

```python
from rest_framework import viewsets

from django_sift.contrib.drf import SearchFilter


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex
```

`SearchFilter` considers at most `search_max_results` (1,000) hits (250 on Typesense, its largest page), and rejects queries over 200 characters. The viewset's `get_queryset()` still scopes the results.

## django-filter

```bash
pip install "django-sift[filters]"
```

Add `"django_filters"` to `INSTALLED_APPS`. A `SearchFilterSet` is a django-filter `FilterSet` that filters a search instead of a queryset:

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


search = ProductFilterSet(request.GET).search
search = ProductFilterSet(request.GET, search=scoped_search).search
```

- `field_name` names index fields. Lookups are the search's own: `exact`, `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull`, `startswith`. Others, such as `icontains`, raise `FieldError`.
- Filters that build `Q` objects, such as `MultipleChoiceFilter`, are converted.
- Invalid values are form errors and are left out, as with any `FilterSet`.
- `SearchView` and `SearchAPIView` take a `filterset_class`, applied after the search form. In DRF, invalid filters are a 400.

## Next

- [Search pages](search-pages.md)
- [Security and limits](security.md)
- [Search API reference](../reference/search-api.md)
