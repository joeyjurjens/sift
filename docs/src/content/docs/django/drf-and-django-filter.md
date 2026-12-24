---
title: DRF and django-filter
description: Serve search from Django REST Framework views, add search to model viewsets, and filter searches with django-filter.
---

This page covers django-sift's support for Django REST Framework and django-filter. Both build on search forms, so a DRF endpoint can share the form of an HTML search page. For endpoints in other frameworks, see [Search APIs](../guides/apis.md).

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

For `collapse()` searches with estimated group counts, the HTML, JSON and DRF views check one page ahead after each full page within the paging limit. This keeps later groups reachable. The count can change as you page, and a short page ends the results.

The view documents the form's fields as OpenAPI query parameters, and the browsable API shows the form in its filter panel.

Like the HTML views, the view is scoped with `get_base_search()`. See [Security in Django](security.md#scope-searches-per-user).

`SearchAPIView` uses DRF's own throttling, with `throttle_scope` and `DEFAULT_THROTTLE_RATES`. See [Django REST Framework](security.md#django-rest-framework) under rate limiting.

A search that a [curation](../guides/relevance.md#curations) redirects answers `{"redirect": url}`. Set `follow_redirects = False` to return results instead.

The view sends the `search_performed` [signal](analytics.md#signals) for each search, as the other search views do. Set `send_search_signals = False` to leave the endpoint out of analytics, for example when a partner's feed or a script calls it.

The view also takes `filterset_class` and `using` (a backend alias).

### Schema and browsable API

`SearchAPIView` sets these up for you. Use them directly to give a view of your own the same documentation:

| Name | What it is |
|---|---|
| `SearchSchema` | An `AutoSchema` that documents the form's fields as OpenAPI query parameters |
| `SearchFormFilter` | A filter backend that only shows the search form, and the filterset's form, in the browsable API's filter panel |
| `form_parameters(form_class)` | The OpenAPI query parameters of a search form's fields |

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

`SearchFilterSet` builds on three helpers in `django_sift.contrib.filters`. `filter_for(name, field, lookup)` makes the django-filter filter for an index field and lookup, as `Meta.fields` does. `FilterableSearch` wraps a search in the part of the QuerySet API that django-filter's filters call. `node_from_q(q)` turns a Django `Q` into search filters.

Filters can use the search's own lookups: `exact`, `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull` and `startswith`. Other lookups, such as `icontains`, raise `FieldError`. Filters that build `Q` objects, such as `MultipleChoiceFilter`, are converted to search filters.

Invalid values become form errors and are left out, as with any `FilterSet`.

`SearchView`, `SearchJsonView` and `SearchAPIView` take a `filterset_class`, which is applied after the search form. In `SearchAPIView`, invalid filters are a 400 response. The demo shop's `/api/search/` endpoint combines a search form with a filterset (`demo/shop/filters.py`).

## See also

- [Search pages](search-pages.md)
- [Security in Django](security.md)
- [Search APIs](../guides/apis.md)
