from django_filters import filters

from django_sift.contrib.filters import SearchFilterSet

from .search import ArticleIndex


class ArticleFilterSet(SearchFilterSet):
    min_views = filters.NumberFilter(field_name="views", lookup_expr="gte")
    categories = filters.MultipleChoiceFilter(
        field_name="category",
        choices=[("dev", "Dev"), ("food", "Food"), ("home", "Home")],
    )
    hide_category = filters.CharFilter(field_name="category", exclude=True)
    views_range = filters.RangeFilter(field_name="views")
    ordering = filters.OrderingFilter(fields=["views"])

    class Meta:
        index = ArticleIndex
        fields = {"tags": ["exact", "in"], "author_name": ["isnull"]}
