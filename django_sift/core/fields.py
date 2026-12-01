"""Index field declarations.

A field is a descriptor with two faces: on the index class it is a typed
reference for building queries (``ArticleIndex.price >= 10``), on a document
instance it is the stored value (``hit.doc.price`` is an ``int``).

Each field type only offers the operations that make sense for it, so the
type checker rejects e.g. ``histogram()`` on a keyword or ``startswith()`` on
a number. Filterable fields override ``==``/``!=`` to return query nodes, so
never test membership of fields with ``in`` on a list; compare names instead.
"""

import datetime as dt
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import (
    TYPE_CHECKING,
    Any,
    NamedTuple,
    Self,
    TypedDict,
    Unpack,
    cast,
    overload,
)

from .facets import CalendarInterval, HistogramFacet, TermsFacet
from .query import (
    AnyOf,
    Compare,
    Comparison,
    Exists,
    FieldBoost,
    GeoDistance,
    Range,
    StartsWith,
)
from .sorting import Sort

if TYPE_CHECKING:
    from .index import Index


class GeoPoint(NamedTuple):
    lat: float
    lon: float


class FieldOptions(TypedDict, total=False):
    searchable: bool
    filterable: bool
    facetable: bool
    sortable: bool
    source: str
    description: str
    options: Mapping[str, Mapping[str, Any]]


class Field[V]:
    type_name: str
    name: str

    def __init__(
        self,
        *,
        searchable: bool = False,
        filterable: bool = False,
        facetable: bool = False,
        sortable: bool = False,
        source: str | None = None,
        description: str = "",
        options: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        """
        ``source`` is a dotted attribute path on the source object (defaults
        to the field name). ``options`` holds per-backend settings keyed by
        backend family, e.g. ``{"elasticsearch": {"analyzer": "dutch"}}``;
        they never leak into the common API.
        """
        self.searchable = searchable
        self.filterable = filterable
        self.facetable = facetable
        self.sortable = sortable
        self.source = source
        self.description = description
        self.options = dict(options or {})

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    @overload
    def __get__(self, instance: None, owner: type) -> Self: ...
    @overload
    def __get__(self, instance: "Index", owner: type) -> V: ...
    def __get__(self, instance: "Index | None", owner: type) -> Self | V:
        if instance is None:
            return self
        # Prepared documents hold every field; values from sources can still
        # be None until optional fields get their own type.
        return cast(V, instance._data.get(self.name))

    def boosted(self, boost: float) -> FieldBoost:
        """This field with a query-time boost, for ``search(fields=[...])``."""
        return FieldBoost(self.name, boost)

    def extract(self, obj: Any) -> Any:
        value = obj
        for part in (self.source or self.name).split("."):
            value = (
                value.get(part)
                if isinstance(value, Mapping)
                else getattr(value, part, None)
            )
            if value is None:
                return None
        return value() if callable(value) else value

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {getattr(self, 'name', '?')}>"


class Filterable[Q]:
    name: str

    def __eq__(self, other: Q) -> Compare:  # ty: ignore[incompatible-method-override]
        return Compare(self.name, Comparison.EQ, other)

    def __ne__(self, other: Q) -> Compare:  # ty: ignore[incompatible-method-override]
        return Compare(self.name, Comparison.NE, other)

    __hash__ = object.__hash__

    def any_of(self, values: Iterable[Q]) -> AnyOf:
        return AnyOf(self.name, tuple(values))

    def exists(self) -> Exists:
        return Exists(self.name)

    def asc(self) -> Sort:
        return Sort(self.name)

    def desc(self) -> Sort:
        return Sort(self.name, descending=True)

    def terms(self, *, size: int = 10, multi: bool = False) -> TermsFacet:
        return TermsFacet(self.name, size=size, multi=multi)


class Ordered[Q]:
    name: str

    def __gt__(self, other: Q) -> Compare:
        return Compare(self.name, Comparison.GT, other)

    def __ge__(self, other: Q) -> Compare:
        return Compare(self.name, Comparison.GTE, other)

    def __lt__(self, other: Q) -> Compare:
        return Compare(self.name, Comparison.LT, other)

    def __le__(self, other: Q) -> Compare:
        return Compare(self.name, Comparison.LTE, other)

    def range(self, lower: Q | None, upper: Q | None) -> Range:
        """Inclusive bounds; ``None`` leaves that side open."""
        return Range(self.name, gte=lower, lte=upper)


class Numeric:
    name: str

    def histogram(self, *, interval: float) -> HistogramFacet:
        return HistogramFacet(self.name, interval=interval)


class Temporal:
    name: str

    def histogram(self, *, interval: CalendarInterval) -> HistogramFacet:
        return HistogramFacet(self.name, interval=interval)


class TextField(Field[str]):
    """Analyzed full text. Not filterable: use a KeywordField for exact values."""

    type_name = "text"

    def __init__(
        self,
        *,
        boost: float = 1.0,
        autocomplete: bool = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        kwargs.setdefault("searchable", True)
        super().__init__(**kwargs)
        self.boost = boost
        self.autocomplete = autocomplete


class KeywordField(Field[str], Filterable[str]):
    type_name = "keyword"

    def startswith(self, value: str) -> StartsWith:
        return StartsWith(self.name, value)


class IntegerField(Field[int], Filterable[int], Ordered[int], Numeric):
    type_name = "integer"


class FloatField(Field[float], Filterable[float], Ordered[float], Numeric):
    type_name = "float"


class DecimalField(Field[Decimal], Filterable[Decimal], Ordered[Decimal], Numeric):
    type_name = "decimal"


class BooleanField(Field[bool], Filterable[bool]):
    type_name = "boolean"


class DateField(Field[dt.date], Filterable[dt.date], Ordered[dt.date], Temporal):
    type_name = "date"


class DateTimeField(
    Field[dt.datetime], Filterable[dt.datetime], Ordered[dt.datetime], Temporal
):
    type_name = "datetime"


class GeoPointField(Field[GeoPoint]):
    type_name = "geo_point"

    def within(self, point: GeoPoint, *, km: float) -> GeoDistance:
        return GeoDistance(self.name, lat=point.lat, lon=point.lon, km=km)


class ListField[T](Field[list[T]], Filterable[T]):
    """Multiple values of ``inner``'s type; filters match if any element matches."""

    def __init__(self, inner: Field[T], **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(**kwargs)
        self.inner = inner
        self.type_name = inner.type_name
