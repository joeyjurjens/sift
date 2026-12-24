"""Index field declarations.

A field is a descriptor with two faces: on the index class it is a typed
reference for building queries (``ArticleIndex.price >= 10``), on a document
instance it is the stored value (``hit.doc.price`` is an ``int``).

Each field type only offers the operations that make sense for it, so the
type checker rejects e.g. ``histogram()`` on a keyword or ``startswith()`` on
a number. Filterable fields override ``==``/``!=`` to return query nodes, so
never test membership of fields with ``in`` on a list; compare names instead.

Values are non-null unless declared ``null=True``, which types them as
``V | None``; ``Index.prepare()`` enforces this when documents are built.
"""

import datetime as dt
import math
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Literal,
    NamedTuple,
    Self,
    TypedDict,
    Unpack,
    cast,
    overload,
)

from python_sift.exceptions import ConfigurationError, DocumentError, FieldError
from python_sift.query.facets import (
    CalendarInterval,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.nodes import (
    AnyOf,
    Compare,
    Comparison,
    Exists,
    FieldBoost,
    GeoBox,
    GeoDistance,
    GeoPolygon,
    Nearest,
    NearestText,
    Range,
    Similarity,
    StartsWith,
)
from python_sift.query.sorting import Sort
from python_sift.schema.paths import read_path

if TYPE_CHECKING:
    from typing_extensions import TypeVar
elif sys.version_info >= (3, 13):
    from typing import TypeVar
else:
    import typing

    # Type parameter defaults (PEP 696) only exist at runtime from 3.13 on;
    # before that they matter to type checkers only, so drop them here.
    def TypeVar(name: str, *, default: Any = None) -> Any:  # noqa: N802
        return typing.TypeVar(name)


if TYPE_CHECKING:
    from python_sift.schema.dimensions import Varying
    from python_sift.schema.embedders import Embedder
    from python_sift.schema.grouping import Grouping
    from python_sift.schema.index import Index
    from python_sift.schema.objects import Composite
    from python_sift.schema.translations import Translate, Translation
    from python_sift.text.analysis import Analyzer
    from python_sift.text.normalizers import Normalizer


MAX_POLYGON_POINTS = 100
"""Corners a ``within_polygon()`` filter may have."""

MAX_EMBED_TEXT = 2000
"""Characters of query text ``nearest_text()`` keeps."""

# Values parsed from text stay within what every backend stores: 64-bit
# integers and decimals of sane magnitude (huge exponents overflow
# PostgreSQL's numeric and the engines' doubles).
INTEGER_RANGE = (-(2**63), 2**63 - 1)
MAX_DECIMAL_EXPONENT = 38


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
    label: str
    options: Mapping[str, Mapping[str, Any]]
    variant_of: str
    translate: "bool | Translate | None"
    per: str | Literal[False] | None


def check_value(value: Any, *, null: bool, field: str, document: str) -> None:
    """Values are non-null unless declared ``null=True``; ``document`` says
    which one is being built, for the error."""
    if value is None and not null:
        raise DocumentError(
            f"{field} is None in {document}; declare the field with null=True "
            "or provide a value."
        )


class Record:
    """Something holding field values: an index's documents, an object's values."""

    _data: dict[str, Any]


class Field[V]:
    type_name: str
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "string"}
    name: str
    parent: "Composite[Any] | None" = None
    """The object or nested field this is a sub-field of."""
    language: str | None = None
    """The text's language (``"en"``, ``"nl"``), for engines that analyse
    text per language; ``None`` is the backend's default."""
    attribute: tuple[str, str] | None = None
    """For fields configuration adds: the attribute source and key read."""
    analyzer: "Analyzer | None" = None
    """A ``python_sift.text.analysis.Analyzer`` for the text, on engines with custom
    analysis; ``None`` uses the language's (or the backend's) analysis."""
    variant_of: str | None = None
    """The field this one is a variant of: no value of its own, the other
    field's value stored another way (exact, as you type, another language),
    so one value can serve several kinds of search."""
    grouping: "Grouping | None" = None
    """For a variant holding its field's values grouped: the
    ``python_sift.schema.grouping.Grouping`` applied (configuration adds these)."""

    translate: "bool | Translate | None" = None
    """Whether the field is stored per language (``python_sift.schema.translations``):
    ``None`` asks the project's translation source, ``True`` or a
    ``sift.Translate(...)`` always, ``False`` never."""
    translation: "Translation | None" = None
    """For a translated field as the index uses it: its languages, where
    values come from, its fallback (a ``python_sift.schema.translations.Translation``)."""
    translated_from: tuple[str, str] | None = None
    """For a field a translated one became: its name and language."""
    per: str | Literal[False] | None = None
    """Which dimension the field has a value per (``python_sift.schema.dimensions``):
    ``None`` asks the registered sources, a name picks one, ``False`` none."""
    varying: "Varying | None" = None
    """For a varying field as the index uses it: a ``python_sift.schema.dimensions.Varying``."""
    varies_from: tuple[str, str, str] | None = None
    """For a field a varying one became: its name, dimension and key."""
    reader: "Callable[[Any], Any] | None" = None
    """For fields whose value isn't at a path of the source object (a
    language's or a dimension key's value, from its source): reads it."""
    object_language: bool = False
    """For the field holding each object's language, when the translation
    source keeps an object per language: searches find their language's."""
    summary_of: "Field[Any] | None" = None
    """For a nested sub-field's smallest or largest value per document
    (``ListField.min()``): that sub-field; filled from the elements."""
    batched: ClassVar[bool] = False
    """Whether values come from ``read_many()`` rather than each document's
    source object."""

    def __init__(
        self,
        *,
        null: bool = False,
        searchable: bool = False,
        filterable: bool = False,
        facetable: bool = False,
        sortable: bool = False,
        source: str | None = None,
        description: str = "",
        label: str = "",
        options: Mapping[str, Mapping[str, Any]] | None = None,
        variant_of: str | None = None,
        translate: "bool | Translate | None" = None,
        per: str | Literal[False] | None = None,
    ) -> None:
        """
        ``source`` is a dotted attribute path on the source object (defaults
        to the field name). ``variant_of`` names another field whose value
        this one stores its own way, e.g. ``title_typed = TextField(
        variant_of="title", autocomplete=True)`` next to a plain ``title``. ``label`` names the field for people (forms,
        facets); the name is used when empty. ``options`` holds per-backend
        settings keyed by backend family, e.g. ``{"elasticsearch":
        {"analyzer": "dutch"}}``; they never leak into the common API.
        ``translate`` stores the field per language: ``None`` (the default)
        when the project's translation source says the source object's
        attribute is translated, ``True`` or ``sift.Translate(...)`` always,
        ``False`` never (``python_sift.schema.translations``).
        """
        self.null = null
        self.searchable = searchable
        self.filterable = filterable
        self.facetable = facetable
        self.sortable = sortable
        self.source = source
        self.description = description
        self.label = label
        self.options = dict(options or {})
        self.translate = translate
        self.per = per
        if variant_of is not None:
            if source is not None:
                raise ConfigurationError(
                    "A variant takes its value from its field; it has no source."
                )
            self.variant_of = variant_of

    @property
    def element(self) -> "Field[Any]":
        """The field of one value: itself, or a list's ``inner`` field."""
        return self

    @property
    def grouped_from(self) -> str | None:
        """For a variant holding grouped values: the field whose values it groups."""
        return self.variant_of if self.grouping is not None else None

    def __set_name__(self, owner: type, name: str) -> None:
        # Only the index declaring the field names it. Field references are
        # also stored on other classes (``label_field = ArticleIndex.title``
        # on a view), which must not rename the shared field.
        from python_sift.schema.index import Index

        if issubclass(owner, Index) and not hasattr(self, "name"):
            self.name = name

    @overload
    def __get__(self, instance: None, owner: type) -> Self: ...
    @overload
    def __get__(self, instance: Record, owner: type) -> V: ...
    @overload
    def __get__(self, instance: object, owner: type) -> Self: ...
    def __get__(self, instance: object, owner: type) -> Self | V:
        if not isinstance(instance, Record):
            # On the index class, or stored on some other class: a reference.
            return self
        return cast(V, instance._data.get(self.name))

    @property
    def display_label(self) -> str:
        """What people call the field: its label, or its name made readable."""
        return self.label or self.name.replace("_", " ").replace(".", " ").capitalize()

    @property
    def json_schema(self) -> dict[str, Any]:
        """The JSON Schema of one value as text gives it, e.g. for OpenAPI."""
        return dict(self._json_schema)

    def parse(self, text: str) -> Any:
        """A value from text people or URLs give (``"40"``, ``"2026-05-01"``).

        Raises ``ValueError`` for text that isn't one, and for numbers
        beyond what every backend stores.
        """
        return self.from_json(text)

    def boosted(self, boost: float) -> FieldBoost:
        """This field with a query-time boost, for ``search(fields=[...])``."""
        return FieldBoost(self.name, boost)

    def extract(self, obj: Any) -> Any:
        if self.reader is not None:
            return self.reader(obj)
        return read_path(obj, self.source or self.name)

    def read_many(self, index: type["Index"], ids: Sequence[str]) -> Mapping[str, Any]:
        """For a ``batched`` field: the values of the documents ``ids``, by
        id, read at once. A document left out has none."""
        raise NotImplementedError

    def normalize(self, value: Any) -> Any:
        """Shape a prepared value before it's stored; runs after ``prepare_*``."""
        return value

    def to_json(self, value: Any) -> Any:
        """The JSON-compatible form used by backends that store JSON.

        It also defines how filter values compare in those backends: ISO
        dates and UTC datetimes sort correctly as text, decimals keep their
        precision as strings.
        """
        return None if value is None else self.encode(value)

    def from_json(self, value: Any) -> Any:
        return None if value is None else self.decode(value)

    def encode(self, value: Any) -> Any:
        return value

    def decode(self, value: Any) -> Any:
        return value

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {getattr(self, 'name', '?')}>"


class FieldMixin:
    """A set of operations field types mix in (filtering, ordering, …).

    Declares, for type checkers, what the ``Field`` it's mixed into
    provides, so code taking e.g. any ``Filterable`` field can use them.
    """

    name: str
    if TYPE_CHECKING:
        type_name: str
        label: str

        @property
        def element(self) -> Field[Any]: ...
        @property
        def display_label(self) -> str: ...
        @property
        def json_schema(self) -> dict[str, Any]: ...
        def parse(self, text: str) -> Any: ...
        def to_json(self, value: Any) -> Any: ...


class Present(FieldMixin):
    def exists(self) -> Exists:
        """Matches documents with a value; negate with ``~`` for missing ones."""
        return Exists(self.name)


class Filterable[Q](Present):
    def __eq__(self, other: Q) -> Compare:  # ty: ignore[incompatible-method-override]
        return Compare(self.name, Comparison.EQ, other)

    def __ne__(self, other: Q) -> Compare:  # ty: ignore[incompatible-method-override]
        return Compare(self.name, Comparison.NE, other)

    __hash__ = object.__hash__

    def any_of(self, values: Iterable[Q]) -> AnyOf:
        return AnyOf(self.name, tuple(values))

    def asc(self) -> Sort:
        return Sort(self.name)

    def desc(self) -> Sort:
        return Sort(self.name, descending=True)

    def terms(self, *, size: int = 10, multi: bool = False) -> TermsFacet:
        return TermsFacet(self.name, size=size, multi=multi)


def _ranges(ranges: Iterable[tuple[Any, Any]]) -> tuple[tuple[Any, Any], ...]:
    result = tuple((lower, upper) for lower, upper in ranges)
    for lower, upper in result:
        if lower is not None and upper is not None and lower >= upper:
            raise FieldError(f"Empty range: {lower!r} to {upper!r}.")
    if not result:
        raise FieldError("Give at least one range.")
    return result


class Summarised(FieldMixin):
    """``min()`` and ``max()`` of a nested field's sortable sub-field: its
    smallest and largest value per document, stored beside the elements to
    sort and filter by. ``order_by(ProductIndex.variants.price.min().asc())``
    puts the product with the cheapest variant first.

    Typed as the sub-field's declared type, which the stored summary has.
    """

    summaries: "dict[str, Any] | None" = None

    def min(self) -> Self:
        return self._summary("min")

    def max(self) -> Self:
        return self._summary("max")

    def _summary(self, kind: str) -> Self:
        if not self.summaries:
            raise FieldError(
                f"{self.name} has no {kind}(): only a sub-field of a NestedField "
                "has one, declared sortable=True on its sift.Object."
            )
        return self.summaries[kind]


class Ordered[Q](Summarised):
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

    def ranges(
        self,
        ranges: Iterable[tuple[Any, Any]],
        *,
        stats: bool = False,
        multi: bool = False,
    ) -> RangeFacet:
        """Counts per ``(lower, upper)`` range; see ``RangeFacet``."""
        return RangeFacet(self.name, ranges=_ranges(ranges), stats=stats, multi=multi)

    def stats(self) -> StatsFacet:
        """The smallest and largest (earliest and latest) value over the
        matching documents."""
        return StatsFacet(self.name)


class Numeric(FieldMixin):
    def histogram(self, *, interval: float) -> HistogramFacet:
        return HistogramFacet(self.name, interval=interval)


class Temporal(FieldMixin):
    def histogram(self, *, interval: CalendarInterval) -> HistogramFacet:
        return HistogramFacet(self.name, interval=interval)


_Str = TypeVar("_Str", default=str)
_Int = TypeVar("_Int", default=int)
_Float = TypeVar("_Float", default=float)
_Decimal = TypeVar("_Decimal", default=Decimal)
_Bool = TypeVar("_Bool", default=bool)
_Date = TypeVar("_Date", default=dt.date)
_DateTime = TypeVar("_DateTime", default=dt.datetime)
_Geo = TypeVar("_Geo", default=GeoPoint)
_Vector = TypeVar("_Vector", default=tuple[float, ...])


class TextField(Field[_Str]):
    """Analyzed full text. Not filterable: use a KeywordField for exact values."""

    type_name = "text"

    def normalize(self, value: Any) -> Any:
        # Highlighting marks matches with these two private-use characters;
        # indexed text must not contain them, or they'd become <mark> tags.
        if isinstance(value, str):
            return value.replace("\ue000", "").replace("\ue001", "")
        return value

    @overload
    def __init__(
        self: "TextField[str]",
        *,
        null: Literal[False] = False,
        boost: float = 1.0,
        autocomplete: bool = False,
        language: str | None = None,
        analyzer: "Analyzer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "TextField[str | None]",
        *,
        null: Literal[True],
        boost: float = 1.0,
        autocomplete: bool = False,
        language: str | None = None,
        analyzer: "Analyzer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(
        self,
        *,
        null: bool = False,
        boost: float = 1.0,
        autocomplete: bool = False,
        language: str | None = None,
        analyzer: "Analyzer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        kwargs.setdefault("searchable", True)
        super().__init__(null=null, **kwargs)
        self.boost = boost
        self.autocomplete = autocomplete
        self.language = language
        self.analyzer = analyzer


class KeywordField(Field[_Str], Filterable[str]):
    type_name = "keyword"

    @overload
    def __init__(
        self: "KeywordField[str]",
        *,
        null: Literal[False] = False,
        normalizer: "Normalizer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "KeywordField[str | None]",
        *,
        null: Literal[True],
        normalizer: "Normalizer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(
        self,
        *,
        null: bool = False,
        normalizer: "Normalizer | None" = None,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        """``normalizer`` (a ``sift.Normalizer``) stores and compares values
        without case, accents or stray spaces; see ``python_sift.text.normalizers``."""
        super().__init__(null=null, **kwargs)
        self.normalizer = normalizer

    def normalize(self, value: Any) -> Any:
        return self.normalizer(value) if self.normalizer is not None else value

    def startswith(self, value: str) -> StartsWith:
        return StartsWith(self.name, value)


class IntegerField(Field[_Int], Filterable[int], Ordered[int], Numeric):
    type_name = "integer"
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "integer"}

    def parse(self, text: str) -> Any:
        value = int(text)
        if not INTEGER_RANGE[0] <= value <= INTEGER_RANGE[1]:
            raise ValueError(f"{text} is beyond 64-bit integers.")
        return value

    def encode(self, value: Any) -> Any:
        return int(value)

    def decode(self, value: Any) -> Any:
        return int(value)

    @overload
    def __init__(
        self: "IntegerField[int]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "IntegerField[int | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class FloatField(Field[_Float], Filterable[float], Ordered[float], Numeric):
    type_name = "float"
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "number"}

    def parse(self, text: str) -> Any:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError(f"{text} isn't a finite number.")
        return value

    def encode(self, value: Any) -> Any:
        return float(value)

    def decode(self, value: Any) -> Any:
        return float(value)

    @overload
    def __init__(
        self: "FloatField[float]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "FloatField[float | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class DecimalField(Field[_Decimal], Filterable[Decimal], Ordered[Decimal], Numeric):
    type_name = "decimal"
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "string", "format": "decimal"}

    def parse(self, text: str) -> Any:
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"{text!r} isn't a number.") from None
        if not value.is_finite() or abs(value.adjusted()) > MAX_DECIMAL_EXPONENT:
            raise ValueError(f"{text} is beyond the decimals every backend stores.")
        return value

    def encode(self, value: Any) -> Any:
        return str(value)

    def decode(self, value: Any) -> Any:
        return Decimal(str(value))

    @overload
    def __init__(
        self: "DecimalField[Decimal]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "DecimalField[Decimal | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class BooleanField(Field[_Bool], Filterable[bool]):
    type_name = "boolean"
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "boolean"}

    def decode(self, value: Any) -> Any:
        return (
            value
            if isinstance(value, bool)
            else str(value).lower() in ("true", "t", "1")
        )

    @overload
    def __init__(
        self: "BooleanField[bool]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "BooleanField[bool | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class DateField(Field[_Date], Filterable[dt.date], Ordered[dt.date], Temporal):
    type_name = "date"
    _json_schema: ClassVar[Mapping[str, str]] = {"type": "string", "format": "date"}

    def parse(self, text: str) -> Any:
        return dt.date.fromisoformat(text)

    def encode(self, value: Any) -> Any:
        return value.isoformat()

    def decode(self, value: Any) -> Any:
        return value if isinstance(value, dt.date) else dt.date.fromisoformat(value)

    @overload
    def __init__(
        self: "DateField[dt.date]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "DateField[dt.date | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class DateTimeField(
    Field[_DateTime], Filterable[dt.datetime], Ordered[dt.datetime], Temporal
):
    type_name = "datetime"
    _json_schema: ClassVar[Mapping[str, str]] = {
        "type": "string",
        "format": "date-time",
    }

    def parse(self, text: str) -> Any:
        return dt.datetime.fromisoformat(text)

    def encode(self, value: Any) -> Any:
        return (value.astimezone(dt.UTC) if value.tzinfo else value).isoformat()

    def decode(self, value: Any) -> Any:
        return (
            value
            if isinstance(value, dt.datetime)
            else dt.datetime.fromisoformat(value)
        )

    @overload
    def __init__(
        self: "DateTimeField[dt.datetime]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "DateTimeField[dt.datetime | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)


class GeoPointField(Field[_Geo], Present):
    type_name = "geo_point"

    def encode(self, value: Any) -> Any:
        return {"lat": value.lat, "lon": value.lon}

    def decode(self, value: Any) -> Any:
        return GeoPoint(float(value["lat"]), float(value["lon"]))

    @overload
    def __init__(
        self: "GeoPointField[GeoPoint]",
        *,
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "GeoPointField[GeoPoint | None]",
        *,
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(self, *, null: bool = False, **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(null=null, **kwargs)

    def within(self, point: GeoPoint, *, km: float) -> GeoDistance:
        return GeoDistance(self.name, lat=point.lat, lon=point.lon, km=km)

    def within_box(self, top_left: GeoPoint, bottom_right: GeoPoint) -> GeoBox:
        """Points inside the box between two corners, e.g. a map's visible area."""
        if top_left.lat < bottom_right.lat:
            raise FieldError(
                "The top-left corner must be north of the bottom-right one."
            )
        return GeoBox(
            self.name,
            top=top_left.lat,
            left=top_left.lon,
            bottom=bottom_right.lat,
            right=bottom_right.lon,
        )

    def within_polygon(self, points: Sequence[GeoPoint]) -> GeoPolygon:
        """Points inside a polygon, e.g. a drawn area or a neighbourhood.

        Give the corners in order (either direction), 3 to
        ``MAX_POLYGON_POINTS``; the last joins the first. Polygons can't
        cross the 180th meridian or contain a pole.
        """
        corners = [(float(point.lat), float(point.lon)) for point in points]
        if len(corners) > 1 and corners[0] == corners[-1]:
            corners.pop()  # a closed ring, as GeoJSON writes them
        if not 3 <= len(corners) <= MAX_POLYGON_POINTS:
            raise FieldError(f"A polygon needs 3 to {MAX_POLYGON_POINTS} corners.")
        for lat, lon in corners:
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise FieldError(
                    f"({lat}, {lon}) isn't a valid latitude and longitude."
                )
        return GeoPolygon(self.name, tuple(corners))

    def by_distance(self, point: GeoPoint, *, descending: bool = False) -> Sort:
        """Sort by distance from ``point``, nearest first; for ``order_by()``."""
        return Sort(self.name, descending=descending, origin=(point.lat, point.lon))


class VectorField(Field[_Vector], Present):
    """An embedding: a fixed number of floats, searched with ``nearest()``.

    ``similarity`` is part of the field because engines build their vector
    indexes for one metric. Vectors come from one of three places:

    - your code: a vector like any other value;
    - a Python ``embedder`` (see ``python_sift.schema.embedders``), which embeds the text
      of ``embed_from`` (field names), or text a ``prepare_<name>()`` hook
      returns, in batches when documents are written;
    - the engine itself, configured in ``options`` (Meilisearch embedders,
      Typesense auto-embedding): sift sends the text and the engine embeds
      it, at indexing and at search time.

    A field may have both a Python embedder and engine options: backends
    whose engine embeds use the engine, the others the embedder.
    ``nearest_text()`` searches by text either way. ``dims`` may be left out
    when the embedder knows it, or when only engines embed.
    """

    type_name = "vector"

    @overload
    def __init__(
        self: "VectorField[tuple[float, ...]]",
        *,
        dims: int | None = None,
        similarity: Similarity = Similarity.COSINE,
        embedder: "Embedder | None" = None,
        embed_from: Sequence[str] = (),
        null: Literal[False] = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    @overload
    def __init__(
        self: "VectorField[tuple[float, ...] | None]",
        *,
        dims: int | None = None,
        similarity: Similarity = Similarity.COSINE,
        embedder: "Embedder | None" = None,
        embed_from: Sequence[str] = (),
        null: Literal[True],
        **kwargs: Unpack[FieldOptions],
    ) -> None: ...
    def __init__(
        self,
        *,
        dims: int | None = None,
        similarity: Similarity = Similarity.COSINE,
        embedder: "Embedder | None" = None,
        embed_from: Sequence[str] = (),
        null: bool = False,
        **kwargs: Unpack[FieldOptions],
    ) -> None:
        super().__init__(null=null, **kwargs)
        if dims is not None and (type(dims) is not int or dims < 1):
            raise ConfigurationError("Vector dimensions must be a positive integer.")
        self._dims = dims
        self.similarity = similarity
        self.embedder = embedder
        self.embed_from = tuple(embed_from)
        if dims is None and embedder is None and not embed_from:
            raise ConfigurationError(
                "A vector field needs dims, an embedder or embed_from."
            )
        # A dims property may load a model; only compare declared sizes.
        lazy = isinstance(getattr(type(embedder), "dims", None), property)
        embedder_dims = None if lazy else getattr(embedder, "dims", None)
        if dims is not None and embedder_dims is not None and embedder_dims != dims:
            raise ConfigurationError(
                f"The embedder makes {embedder_dims}-dimensional vectors, not {dims}."
            )

    @property
    def dims(self) -> int:
        """The vector size: declared, or the Python embedder's."""
        if self._dims is not None:
            return self._dims
        if self.embedder is not None:
            return int(self.embedder.dims)
        raise ConfigurationError(
            f"{getattr(self, 'name', 'This vector field')} has no dims: declare "
            "dims=, or give it an embedder, for backends that store vectors."
        )

    @property
    def embeds(self) -> bool:
        """Whether documents give text to embed rather than vectors."""
        return self.embedder is not None or bool(self.embed_from)

    def normalize(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            return value  # text, embedded when written (or by the engine)
        vector = tuple(float(x) for x in value)
        if not vector or not all(map(math.isfinite, vector)):
            raise DocumentError(
                f"{self.name} needs a nonempty vector of finite numbers."
            )
        if self._dims is not None and len(vector) != self._dims:
            raise DocumentError(
                f"{self.name} has {self._dims} dimensions; got a vector of {len(vector)}."
            )
        return vector

    def encode(self, value: Any) -> Any:
        return value if isinstance(value, str) else list(value)

    def decode(self, value: Any) -> Any:
        if value is None or isinstance(value, str):
            return value
        return tuple(float(x) for x in value)

    def nearest_text(self, text: str, *, k: int = 10) -> NearestText:
        """The ``k`` documents closest to ``text``.

        The text is embedded by the engine where it embeds this field, and
        by the field's Python embedder elsewhere.
        """
        if not text.strip():
            raise FieldError("nearest_text() needs some text.")
        return NearestText(self.name, text[:MAX_EMBED_TEXT], k)

    def embed_query(self, node: NearestText) -> Nearest:
        """``node`` as a vector query, embedded with the Python embedder."""
        if self.embedder is None:
            raise ConfigurationError(
                f"{self.name} has no Python embedder, and this backend's engine "
                "doesn't embed it; give the field an embedder= or engine options."
            )
        (vector,) = self.embedder.embed([node.text])
        return self.nearest(vector, k=node.k)

    def nearest(self, vector: Iterable[float], *, k: int = 10) -> Nearest:
        """The ``k`` documents closest to ``vector``; use as the search's query."""
        query = tuple(float(x) for x in vector)
        if self._dims is not None and len(query) != self._dims:
            raise FieldError(
                f"{self.name} has {self._dims} dimensions; got a vector of {len(query)}."
            )
        return Nearest(self.name, query, k)


class ListField[T](Field[list[T]], Filterable[T], Summarised):
    """Multiple values of ``inner``'s type; filters match if any element matches.

    Never null: a missing value is stored as an empty list.
    """

    def __init__(self, inner: Field[T], **kwargs: Unpack[FieldOptions]) -> None:
        super().__init__(**kwargs)
        self.inner = inner
        self.type_name = inner.type_name

    @property
    def element(self) -> Field[T]:
        return self.inner

    @property
    def json_schema(self) -> dict[str, Any]:
        return self.inner.json_schema

    def parse(self, text: str) -> Any:
        """One element's value: what a list's filters compare with."""
        return self.inner.parse(text)

    @property
    def boost(self) -> float:
        return getattr(self.inner, "boost", 1.0)

    def normalize(self, value: Any) -> Any:
        return [] if value is None else [self.inner.normalize(item) for item in value]

    def encode(self, value: Any) -> Any:
        return [self.inner.to_json(item) for item in value]

    def decode(self, value: Any) -> Any:
        return [self.inner.from_json(item) for item in value]
