# Django REST Framework and django-filter

## django-filter

`pip install django-sift[filters]` and add `"django_filters"` to `INSTALLED_APPS` (django-filter needs it for its widget templates). A `SearchFilterSet` is a django-filter `FilterSet` that filters a search instead of a queryset, so the familiar filters work on every backend:

```python
from django_filters import filters
from django_sift.contrib.filters import SearchFilterSet


class ProductFilterSet(SearchFilterSet):
    min_rating = filters.NumberFilter(field_name="rating", lookup_expr="gte")
    price = filters.RangeFilter()
    ordering = filters.OrderingFilter(fields=["price", "rating"])

    class Meta:
        index = ProductIndex
        fields = {
            "brand": ["exact", "in"],
            "in_stock": ["exact"],
        }  # generated from index fields


search = ProductFilterSet(
    request.GET
).search  # or ProductFilterSet(request.GET, search=some_search)
```

`field_name` refers to index fields, and lookups are the search's own (`exact`, `in`, `gt`/`gte`/`lt`/`lte`, `range`, `isnull`, `startswith`); unsupported ones such as `icontains` raise `FieldError`. Filters that build Django `Q` objects, such as `MultipleChoiceFilter`, are converted. Invalid values are form errors and are left out, as with any `FilterSet`. Views and `SearchAPIView` take a `filterset_class`, applied after the search form; for DRF, invalid filters are a 400.

## Django REST Framework

`pip install django-sift[drf]`.

```python
from django_sift.contrib.drf import SearchAPIView, SearchFilter, SearchPagination


class ArticleSearchPagination(SearchPagination):  # DRF's PageNumberPagination
    page_size = 20
    page_size_query_param = "size"
    max_page_size = 100


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm  # the same form as the HTML view
    pagination_class = ArticleSearchPagination
    document_fields = ["title", "category"]  # or serializer_class = ArticleSerializer


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):  # an existing viewset
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex  # ?q=... narrows to hits, in relevance order
```

`SearchAPIView` responds like DRF's page-number pagination, with facets and a "did you mean" added:

```json
{"count": 42, "next": "...?page=3", "previous": "...?page=1",
 "results": [{"id": "7", "score": 3.2, "highlights": {}, "document": {...}}],
 "facets": {"category": [{"value": "dev", "label": "Development (12)", "count": 12, "selected": true}]},
 "suggestion": null}
```

It handles a search as the JSON view does (both use `django_sift.searching.SearchRequest`): facets are keyed by the form's names, with the widget's labels and the values' looks; a search the admin redirects answers `{"redirect": url}` (`follow_redirects = False` turns that off; never while `sift_typing` is sent); a `sift_remove` redirects to the clean URL; and searches are recorded for analytics, with reformulations, except those made while typing.

It's built on DRF's extension points: a `GenericAPIView` (`get_serializer()`, `pagination_class`), with `SearchPagination` extending `PageNumberPagination` (page size parameters, links and the paginated OpenAPI schema come from DRF), and a schema class that documents the form's fields as OpenAPI query parameters.

Results need either `serializer_class` (model objects through your serializer) or `document_fields` (a list, or `"__all__"`), so indexed internal fields aren't published by accident. Invalid parameters are a 400 with the form's errors; invalid or too-deep pages are a 404, as in DRF. In the browsable API, the search form (and filterset form) appears in DRF's filter panel. `SearchFilter` considers at most `search_max_results` (default 1000) hits, and rejects queries over 200 characters.

