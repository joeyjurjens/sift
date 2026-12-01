from django_filters import filters

from django_sift.contrib.filters import SearchFilterSet

from .search import ProductIndex


class ProductFilterSet(SearchFilterSet):
    """django-filter on the search API: /api/search/?min_rating=4&released_after=2025-06-01"""

    min_rating = filters.NumberFilter(field_name="rating", lookup_expr="gte")
    released_after = filters.DateFilter(field_name="released", lookup_expr="gte")
    ordering = filters.OrderingFilter(fields=["price", "rating", "released"])

    class Meta:
        index = ProductIndex
        fields = {"brand": ["exact", "in"], "in_stock": ["exact"]}
