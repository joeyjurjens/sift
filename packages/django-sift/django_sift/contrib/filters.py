"""django-filter integration (``pip install django-sift[filters]``).

``SearchFilterSet`` is a django-filter ``FilterSet`` that filters a search
instead of a queryset, so the usual filters work on any backend::

    class ProductFilterSet(SearchFilterSet):
        name = filters.CharFilter(field_name="brand")
        price = filters.RangeFilter()
        ordering = filters.OrderingFilter(fields=["price", "rating"])

        class Meta:
            index = ProductIndex
            fields = {"category": ["exact", "in"], "rating": ["gte"]}

    search = ProductFilterSet(request.GET).search

Filters address index fields and use the search's lookups (``exact``,
``in``, ``gt``/``gte``/``lt``/``lte``, ``range``, ``isnull``,
``startswith``); others, such as ``icontains``, raise ``FieldError``.
``Meta.fields`` generates filters from index fields like ``Meta.model``
does for models. Views and ``SearchAPIView`` accept a ``filterset_class``.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Self

from django.core.exceptions import ImproperlyConfigured
from django.db import models

from django_filters import filters
from django_filters.filterset import FilterSet

from sift.query.lookups import Q
from sift.query.nodes import And, Node, Not, Or
from sift.query.search import Search
from sift.query.sorting import Sort
from sift.schema.fields import Field, ListField
from sift.schema.index import Index


def node_from_q(q: models.Q) -> Node | None:
    """Convert a Django ``Q`` (as filters build them) into search nodes."""
    parts: list[Node] = []
    for child in q.children:
        if isinstance(child, models.Q):
            node = node_from_q(child)
            if node is not None:
                parts.append(node)
        elif isinstance(child, tuple) and len(child) == 2:
            parts.append(Q(**{child[0]: child[1]}))
        else:
            raise TypeError(f"Can't turn {child!r} into a search filter.")
    if not parts:
        return None
    combine = Or if q.connector == models.Q.OR else And
    node = parts[0] if len(parts) == 1 else combine(tuple(parts))
    return Not(node) if q.negated else node


class FilterableSearch:
    """The part of the QuerySet API that django-filter's filters call, over a Search."""

    def __init__(self, search: Search[Any]) -> None:
        self.search = search

    @property
    def model(self) -> type[models.Model] | None:
        get_model = getattr(self.search.index, "get_model", None)
        return get_model() if callable(get_model) else None

    def all(self) -> Self:
        return self

    def distinct(self, *fields: str) -> Self:
        # Hits are documents, which are distinct already.
        return self

    def _nodes(self, args: Sequence[Any], kwargs: Mapping[str, Any]) -> list[Node]:
        nodes = [node for arg in args if (node := node_from_q(arg)) is not None]
        if kwargs:
            nodes.append(Q(**kwargs))
        return nodes

    def filter(self, *args: Any, **kwargs: Any) -> "FilterableSearch":
        nodes = self._nodes(args, kwargs)
        return FilterableSearch(self.search.filter(*nodes)) if nodes else self

    def exclude(self, *args: Any, **kwargs: Any) -> "FilterableSearch":
        nodes = self._nodes(args, kwargs)
        return FilterableSearch(self.search.exclude(*nodes)) if nodes else self

    def order_by(self, *fields: str) -> "FilterableSearch":
        sorts = [
            Sort(name.lstrip("-"), descending=name.startswith("-")) for name in fields
        ]
        return FilterableSearch(self.search.order_by(*sorts))


_FILTER_TYPES: dict[str, type[filters.Filter]] = {
    "keyword": filters.CharFilter,
    "integer": filters.NumberFilter,
    "float": filters.NumberFilter,
    "decimal": filters.NumberFilter,
    "boolean": filters.BooleanFilter,
    "date": filters.DateFilter,
    "datetime": filters.DateTimeFilter,
}


def filter_for(name: str, field: Field[Any], lookup: str) -> filters.Filter:
    """A django-filter filter for an index field and lookup."""
    element = field.inner if isinstance(field, ListField) else field
    base = _FILTER_TYPES.get(element.type_name)
    if base is None:
        raise TypeError(
            f"No filter for {name!r} ({element.type_name}); declare one explicitly."
        )
    if lookup == "isnull":
        return filters.BooleanFilter(field_name=name, lookup_expr="isnull")
    if lookup == "in":
        in_filter = type(f"{base.__name__}In", (filters.BaseInFilter, base), {})
        return in_filter(field_name=name, lookup_expr="in")
    if lookup == "range":
        range_filter = (
            filters.DateFromToRangeFilter
            if element.type_name in ("date", "datetime")
            else filters.RangeFilter
        )
        return range_filter(field_name=name)
    return base(field_name=name, lookup_expr=lookup)


class SearchFilterSet(FilterSet):
    """A ``FilterSet`` over a search. ``Meta.index`` names the index."""

    def __init__(
        self,
        data: Any = None,
        search: Search[Any] | None = None,
        *,
        request: Any = None,
        prefix: str | None = None,
    ) -> None:
        if search is None:
            # The view passes the search it scoped for the request.
            search = self.get_index().search()
        super().__init__(data, FilterableSearch(search), request=request, prefix=prefix)

    @classmethod
    def get_index(cls) -> type[Index]:
        index = getattr(getattr(cls, "Meta", None), "index", None)
        if index is None:
            raise ImproperlyConfigured(
                f"{cls.__name__} needs Meta.index, or a search to filter."
            )
        return index

    @classmethod
    def get_filters(cls) -> dict[str, filters.Filter]:
        declared = super().get_filters()
        index = getattr(getattr(cls, "Meta", None), "index", None)
        fields = getattr(getattr(cls, "Meta", None), "fields", None)
        if index is None or not fields:
            return declared
        lookups = (
            fields
            if isinstance(fields, Mapping)
            else {name: ["exact"] for name in fields}
        )
        generated = {}
        for name, names in lookups.items():
            for lookup in names:
                key = name if lookup == "exact" else f"{name}__{lookup}"
                if key not in declared:
                    generated[key] = filter_for(name, index.get_field(name), lookup)
        return {**generated, **declared}

    def filter_queryset(self, queryset: Any) -> Any:
        # As FilterSet's, without asserting that a real QuerySet comes back.
        for name, value in self.form.cleaned_data.items():
            queryset = self.filters[name].filter(queryset, value)
        return queryset

    @property
    def search(self) -> Search[Any]:
        """The filtered search; invalid filters are skipped (see ``errors``)."""
        return self.qs.search
