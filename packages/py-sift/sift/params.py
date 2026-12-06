"""Search parameters: turn untrusted request input into a ``Search``.

Declare what a search page or endpoint accepts once; any framework can then
parse its query string with it::

    class ProductSearch(sift.SearchParams):
        q = sift.params.Text()
        brand = sift.params.Facet(ProductIndex.brand)
        price = sift.params.Range(ProductIndex.price)       # price_min, price_max
        sort = sift.params.Sort({
            "relevance": ("Relevance", sift.score.desc()),
            "cheapest": ("Cheapest first", ProductIndex.price.asc()),
        })
        page = sift.params.Page(size=20, max_size=100)

        class Meta:
            index = ProductIndex

    parsed = ProductSearch.parse(request.args)   # Flask, Starlette, Django, dicts
    results = parsed.search().execute()
    data = parsed.to_json(results, fields=["name", "price"])

Only declared parameters are read, every value is converted to its field's
type, and the limits that keep requests cheap are enforced here: text
length, number of facet values, page size and paging depth. Invalid
parameters are reported in ``errors`` (``parse(..., strict=True)`` raises)
and left out of the search, so a bad filter never breaks the page.
"""

import copy
import datetime as dt
import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, Self, cast

from sift.display import looks as looks_
from sift.exceptions import SiftError
from sift.query import picking
from sift.query.cursor import InvalidCursor
from sift.query.facets import Bucket
from sift.query.nodes import FieldBoost, UserQuery
from sift.query.sorting import Sort as SortOrder
from sift.query.sorting import score
from sift.schema import periods
from sift.schema.fields import Field, ListField

if TYPE_CHECKING:
    from sift.query.search import Search
    from sift.results import Results
    from sift.schema.index import Index

type Labels = Mapping[Any, str] | Callable[[Any], str]

MAX_TEXT_LENGTH = 200
MAX_SELECTED = 20
MAX_RESULTS = 10_000


class QueryData(Protocol):
    """A multi-valued mapping: Django's ``QueryDict``, Werkzeug's ``MultiDict``,
    Starlette's ``QueryParams``."""

    def getlist(self, key: str) -> list[str]: ...


class _Plain:
    """A plain dict as ``QueryData``: values are strings or lists of strings."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.data = data

    def getlist(self, key: str) -> list[str]:
        value = self.data.get(key)
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]


def as_query_data(data: QueryData | Mapping[str, Any] | None) -> QueryData:
    if data is None:
        return _Plain({})
    if isinstance(data, Mapping) and not callable(getattr(data, "getlist", None)):
        return _Plain(data)
    return cast(QueryData, data)


class ParamError(SiftError):
    """Why one parameter's value was rejected; ``str()`` is a user-facing message.

    ``message`` uses ``%(name)s`` placeholders filled from ``params``, so
    integrations can translate it (Django's ``ValidationError`` works alike).
    """

    def __init__(
        self, code: str, message: str, params: Mapping[str, Any] | None = None
    ) -> None:
        self.code = code
        self.message = message
        self.params = dict(params or {})
        super().__init__(str(self))

    def __str__(self) -> str:
        return self.message % self.params if self.params else self.message


class InvalidParams(SiftError):
    def __init__(self, errors: Mapping[str, list[ParamError]]) -> None:
        self.errors = dict(errors)
        super().__init__(
            "; ".join(f"{name}: {error}" for name, e in errors.items() for error in e)
        )


def _first(values: list[str]) -> str:
    """The last value wins for single-valued parameters, as in most frameworks."""
    return values[-1].strip() if values else ""


def _json_type(declared: Field[Any]) -> dict[str, Any]:
    return {
        "integer": {"type": "integer"},
        "float": {"type": "number"},
        "decimal": {"type": "string", "format": "decimal"},
        "boolean": {"type": "boolean"},
        "date": {"type": "string", "format": "date"},
        "datetime": {"type": "string", "format": "date-time"},
    }.get(declared.type_name, {"type": "string"})


def _element(declared: Any) -> Field[Any]:
    return declared.inner if isinstance(declared, ListField) else declared


class Param[V]:
    """One parameter (or a group, like a range's min and max) of a search.

    Subclasses convert raw strings (``convert``), apply the value to a search
    (``apply``) and describe their query keys for OpenAPI (``openapi``).
    ``parse`` reads the raw strings from request data.
    """

    name: str = ""
    help: str = ""

    def __set_name__(self, owner: type, name: str) -> None:
        if not self.name:
            self.name = name

    def keys(self) -> list[str]:
        """The query string keys this parameter reads."""
        return [self.name]

    def raw(self, data: QueryData) -> Any:
        return _first(data.getlist(self.name))

    def is_empty(self, raw: Any) -> bool:
        return raw in ("", None, [], ())

    def parse(self, data: QueryData) -> V | None:
        raw = self.raw(data)
        return None if self.is_empty(raw) else self.convert(raw)

    def convert(self, raw: Any) -> V:
        """``raw`` (strings from the request) as a value; raises ``ParamError``."""
        raise NotImplementedError

    def apply(self, search: "Search[Any]", value: V | None) -> "Search[Any]":
        return search

    def openapi(self) -> list[dict[str, Any]]:
        return [self._parameter(self.name, {"type": "string"})]

    def _parameter(
        self, name: str, schema: dict[str, Any], **extra: Any
    ) -> dict[str, Any]:
        return {
            "name": name,
            "in": "query",
            "required": False,
            "description": self.help or name.replace("_", " "),
            "schema": schema,
            **extra,
        }


class Text(Param[str]):
    """Free text, matched by ``search.query()`` in ``fields`` (default: all searchable).

    ``syntax=True`` reads what people type into search boxes: quoted
    phrases, ``-exclusions`` and ``or`` (``sift.UserQuery``), with every
    other word required. ``profile`` names the search profile the text is
    read with (``sift.query.profiles``), instead of the index's ``main`` one.
    """

    def __init__(
        self,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        max_length: int = MAX_TEXT_LENGTH,
        syntax: bool = False,
        profile: str | None = None,
        name: str = "",
        help: str = "",
    ) -> None:
        if fields is not None and profile is not None:
            raise TypeError("Give fields= or profile=, not both.")
        self.profile = profile
        self.fields = fields
        self.max_length = max_length
        self.syntax = syntax
        self.name = name
        self.help = help or "Text to search for."

    def convert(self, raw: Any) -> str:
        text = str(raw).strip()
        if len(text) > self.max_length:
            raise ParamError(
                "max_length",
                "Ensure this value has at most %(limit)d characters.",
                {"limit": self.max_length},
            )
        return text

    def apply(self, search: "Search[Any]", value: str | None) -> "Search[Any]":
        if not value:
            return search
        if self.syntax:
            # Quotes, -exclusions and "or", as typed; see sift.query.syntax.
            boosts = tuple(
                item if isinstance(item, FieldBoost) else FieldBoost(item.name)
                for item in self.fields or ()
            )
            return search.query(UserQuery(value, fields=boosts))
        if self.profile is not None:
            return search.query(value, profile=self.profile)
        return search.query(value, fields=self.fields)

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(self.name, {"type": "string", "maxLength": self.max_length})
        ]


class Facet(Param[list[Any]]):
    """Facet values to select; the facet's counts come with the results.

    ``multi=True`` (the default) makes the facet disjunctive, so users can
    pick several values, at most ``max_selected``. ``looks`` say how values
    show: labels, colours, images (``sift.display.looks``); ``labels`` is short for
    a ``Labels`` look.
    """

    def __init__(
        self,
        field: Any,
        *,
        multi: bool = True,
        size: int = 10,
        max_selected: int = MAX_SELECTED,
        labels: Labels | None = None,
        name: str = "",
        help: str = "",
        looks: Sequence[looks_.Look] = (),
    ) -> None:
        self.field = field
        self.multi = multi
        self.size = size
        self.max_selected = max_selected
        self.name = name
        self.help = help
        self.looks: tuple[looks_.Look, ...] = (
            *(() if labels is None else (looks_.Labels(labels),)),
            *looks,
        )

    def raw(self, data: QueryData) -> list[str]:
        return [value for value in data.getlist(self.name) if value != ""]

    def convert(self, raw: Any) -> list[Any]:
        values = [raw] if isinstance(raw, str) else list(raw)
        if len(values) > self.max_selected:
            raise ParamError(
                "max_selected",
                "Select at most %(limit)d values.",
                {"limit": self.max_selected},
            )
        inner = _element(self.field)
        try:
            if any(len(value) > 1024 for value in values):
                raise ValueError("too long")
            converted = [inner.from_json(value) for value in values]
            if inner.type_name in ("integer", "float", "decimal"):
                converted = [check_number(inner, value) for value in converted]
            return list(dict.fromkeys(converted))
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ParamError(
                "invalid_choice", "Select a valid choice: %(value)s.", {"value": values}
            ) from exc

    def apply(self, search: "Search[Any]", value: list[Any] | None) -> "Search[Any]":
        facet = self.field.terms(size=self.size, multi=self.multi)
        return search.facet(facet.select(*(value or ())))

    def key(self, value: Any) -> str:
        """The string a choice sends for ``value``, e.g. a checkbox's value."""
        return str(_element(self.field).to_json(value))

    def label(self, value: Any) -> str:
        found = self.look(looks_.LABEL, value)
        return str(found) if found is not None else str(value)

    def look(self, kind: str, value: Any) -> Any:
        """``value``'s look of ``kind`` (``"colour"``, ``"image"``…), if any."""
        return looks_.first(self.looks, kind, value)

    def kinds(self) -> set[str]:
        """The kinds of look this facet has."""
        return {look.kind for look in self.looks}

    def with_looks(self, *looks: looks_.Look) -> Self:
        """A copy whose ``looks`` come before its own."""
        result = copy.copy(self)
        result.looks = (*looks, *self.looks)
        return result

    def buckets(self, results: "Results[Any]") -> tuple[Bucket, ...]:
        return results.facets[self.field.name].buckets

    def describe(self, results: "Results[Any]") -> list[dict[str, Any]]:
        return self.describe_buckets(self.buckets(results))

    def describe_buckets(self, buckets: Sequence[Bucket]) -> list[dict[str, Any]]:
        inner = _element(self.field)
        described = []
        for bucket in buckets:
            item = {
                "value": self.json_value(inner, bucket.value),
                "label": self.label(bucket.value),
                "count": bucket.count,
                "selected": bucket.selected,
            }
            for kind in sorted(self.kinds() - {looks_.LABEL}):
                found = self.look(kind, bucket.value)
                if found is not None:
                    item[kind] = found
            described.append(item)
        return described

    def json_value(self, inner: Field[Any], value: Any) -> Any:
        return inner.to_json(value)

    def openapi(self) -> list[dict[str, Any]]:
        schema = {
            "type": "array",
            "items": _json_type(_element(self.field)),
            "maxItems": self.max_selected,
        }
        return [self._parameter(self.name, schema, style="form", explode=True)]


# Request numbers stay within what every backend stores: 64-bit integers
# and decimals of sane magnitude (huge exponents overflow PostgreSQL's
# numeric and the engines' doubles).
_INT_RANGE = (-(2**63), 2**63 - 1)
_MAX_DECIMAL_EXPONENT = 38


def check_number(declared: Field[Any], value: Any) -> Any:
    """``value`` if it's a storable number for ``declared``; raises ``ValueError``."""
    kind = declared.type_name
    if kind == "integer" and not (_INT_RANGE[0] <= value <= _INT_RANGE[1]):
        raise ValueError("integer out of range")
    if kind == "float" and not math.isfinite(value):
        raise ValueError("not a finite number")
    if kind == "decimal" and (
        not value.is_finite() or abs(value.adjusted()) > _MAX_DECIMAL_EXPONENT
    ):
        raise ValueError("decimal out of range")
    return value


def _convert_bound(declared: Field[Any], raw: str) -> Any:
    kind = declared.type_name
    if len(raw) > 64:
        raise ValueError("too long")
    if kind == "integer":
        return check_number(declared, int(raw))
    if kind == "float":
        return check_number(declared, float(raw))
    if kind == "decimal":
        return check_number(declared, Decimal(raw))
    if kind == "date":
        return dt.date.fromisoformat(raw)
    if kind == "datetime":
        return dt.datetime.fromisoformat(raw)
    raise ValueError(f"Can't range over {kind} values.")


RANGED_TYPES = frozenset({"integer", "float", "decimal", "date", "datetime"})


def label_of(declared: Field[Any]) -> str:
    """What people call a field: its label, or its name made readable."""
    return (
        declared.label or declared.name.replace("_", " ").replace(".", " ").capitalize()
    )


def sort_labels(declared: Field[Any]) -> tuple[str, str]:
    """Names for sorting by a field, ascending and descending."""
    label = label_of(declared)
    if declared.type_name in ("date", "datetime"):
        return f"{label}, oldest first", f"{label}, newest first"
    if declared.type_name in ("integer", "float", "decimal"):
        return f"{label}, low to high", f"{label}, high to low"
    return f"{label}, A–Z", f"{label}, Z–A"


class Range(Param[tuple[Any, Any]]):
    """Lower and upper bounds (``<name>_min``, ``<name>_max``), both optional."""

    def __init__(self, field: Any, *, name: str = "", help: str = "") -> None:
        if getattr(field, "type_name", None) not in RANGED_TYPES or isinstance(
            field, ListField
        ):
            raise TypeError(f"Range needs a number or date field, not {field!r}.")
        self.field = field
        self.name = name
        self.help = help

    def keys(self) -> list[str]:
        return [f"{self.name}_min", f"{self.name}_max"]

    def raw(self, data: QueryData) -> tuple[str, str]:
        lower, upper = self.keys()
        return _first(data.getlist(lower)), _first(data.getlist(upper))

    def is_empty(self, raw: Any) -> bool:
        return not any(raw)

    def convert(self, raw: Any) -> tuple[Any, Any]:
        lower, upper = (list(raw) + ["", ""])[:2]
        try:
            bounds = tuple(
                _convert_bound(self.field, str(bound).strip())
                if bound not in ("", None)
                else None
                for bound in (lower, upper)
            )
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ParamError(
                "invalid", "Enter a valid %(type)s.", {"type": self.field.type_name}
            ) from exc
        lowest, highest = bounds
        if lowest is not None and highest is not None and lowest > highest:
            raise ParamError("inverted", "The minimum is above the maximum.")
        return bounds[0], bounds[1]

    def apply(
        self, search: "Search[Any]", value: tuple[Any, Any] | None
    ) -> "Search[Any]":
        return search.filter(self.field.range(*value)) if value else search

    def openapi(self) -> list[dict[str, Any]]:
        schema = _json_type(self.field)
        return [
            self._parameter(
                key, schema, description=f"{self.help or self.name} ({end})"
            )
            for key, end in zip(self.keys(), ("minimum", "maximum"), strict=True)
        ]


class Period(Param[tuple[dt.date, dt.date]]):
    """A span of days (``<name>_from``, ``<name>_to``) asked of a period
    field (``sift.Period``): one period ``covers`` it (the default: free for
    the whole stay), ``overlaps`` it or lies ``within`` it. One day alone is
    a span of that day."""

    RELATIONS = ("covers", "overlaps", "within")

    def __init__(
        self,
        field: Any,
        *,
        relation: Literal["covers", "overlaps", "within"] = "covers",
        name: str = "",
        help: str = "",
    ) -> None:
        if not (isinstance(field, type) and issubclass(field, periods.Period)):
            raise TypeError(f"Period needs a sift.Period field, not {field!r}.")
        if relation not in self.RELATIONS:
            raise ValueError(
                f"relation is one of {', '.join(self.RELATIONS)}, not {relation!r}."
            )
        self.field = field
        self.relation = relation
        self.name = name
        self.help = help

    def keys(self) -> list[str]:
        return [f"{self.name}_from", f"{self.name}_to"]

    def raw(self, data: QueryData) -> tuple[str, str]:
        start, end = self.keys()
        return _first(data.getlist(start)), _first(data.getlist(end))

    def is_empty(self, raw: Any) -> bool:
        return not any(raw)

    def convert(self, raw: Any) -> tuple[dt.date, dt.date]:
        given = [str(day).strip() for day in (list(raw) + ["", ""])[:2]]
        try:
            days = [
                _convert_bound(self.field.start, day) if day else None for day in given
            ]
        except (TypeError, ValueError) as exc:
            raise ParamError(
                "invalid",
                "Enter a valid %(type)s.",
                {"type": self.field.start.type_name},
            ) from exc
        start, end = days[0] or days[1], days[1] or days[0]
        if start is None or end is None:
            raise ParamError("invalid", "Enter a date.")
        if start > end:
            raise ParamError("inverted", "The start is after the end.")
        return start, end

    def apply(
        self, search: "Search[Any]", value: tuple[dt.date, dt.date] | None
    ) -> "Search[Any]":
        if not value:
            return search
        return search.filter(getattr(self.field, self.relation)(*value))

    def openapi(self) -> list[dict[str, Any]]:
        schema = _json_type(self.field.start)
        return [
            self._parameter(
                key, schema, description=f"{self.help or self.name} ({end})"
            )
            for key, end in zip(self.keys(), ("first day", "last day"), strict=True)
        ]


@dataclass(frozen=True)
class Band:
    """A named range for ``Buckets``: ``lower`` inclusive, ``upper``
    exclusive, ``None`` for an open end, e.g. ``Band("4 stars & up", 4,
    None)`` or ``Band("Under €50", None, 50)``."""

    label: str
    lower: Any = None
    upper: Any = None

    @property
    def bounds(self) -> tuple[Any, Any]:
        return self.lower, self.upper


MAX_BANDS = 50


class Buckets(Facet):
    """Checkboxes for named ranges of a number or date field, each with
    its count: "4 stars & up", "Under €50", "This year".

    A choice's value is its bounds, ``4..`` or ``50..100`` or ``..50``
    (dates as ``2026-01-01..``), so URLs stay readable and survive
    relabelling. With ``multi=True`` (the default) several can be picked:
    hits fall in any of them, and the counts don't narrow to the picks.
    """

    def __init__(
        self,
        field: Any,
        bands: Sequence["Band | tuple[str, Any, Any]"],
        *,
        multi: bool = True,
        name: str = "",
        help: str = "",
    ) -> None:
        if getattr(field, "type_name", None) not in RANGED_TYPES or isinstance(
            field, ListField
        ):
            raise TypeError(f"Buckets need a number or date field, not {field!r}.")
        built = tuple(band if isinstance(band, Band) else Band(*band) for band in bands)
        if not built or len(built) > MAX_BANDS:
            raise ValueError(f"Give between 1 and {MAX_BANDS} bands.")
        for band in built:
            if (
                band.lower is not None
                and band.upper is not None
                and band.lower >= band.upper
            ):
                raise ValueError(
                    f"{band.label!r} is empty: {band.lower!r} to {band.upper!r}."
                )
        if len({band.bounds for band in built}) != len(built):
            raise ValueError("Two bands have the same bounds.")
        super().__init__(
            field,
            multi=multi,
            size=len(built),
            max_selected=len(built),
            name=name,
            help=help,
        )
        self.bands = built
        self._by_key = {self.key(band.bounds): band for band in built}

    def key(self, value: Any) -> str:
        lower, upper = value
        return "..".join(self._bound_key(bound) for bound in (lower, upper))

    def _bound_key(self, bound: Any) -> str:
        """``4``, not ``4.0``: whole numbers stay whole, whatever the type."""
        if bound is None:
            return ""
        if isinstance(bound, float | Decimal) and bound == int(bound):
            return str(int(bound))
        return str(self.field.to_json(bound))

    def label(self, value: Any) -> str:
        found = self._by_key.get(self.key(value))
        return found.label if found is not None else self.key(value)

    def convert(self, raw: Any) -> list[Any]:
        values = [raw] if isinstance(raw, str) else list(raw)
        unknown = [value for value in values if value not in self._by_key]
        if unknown:
            raise ParamError(
                "invalid_choice",
                "Select a valid choice: %(value)s.",
                {"value": unknown},
            )
        return list(dict.fromkeys(self._by_key[value].bounds for value in values))

    def apply(self, search: "Search[Any]", value: list[Any] | None) -> "Search[Any]":
        facet = self.field.ranges(
            [band.bounds for band in self.bands], multi=self.multi
        )
        return search.facet(facet.select(*(value or ())))

    def json_value(self, inner: Field[Any], value: Any) -> Any:
        return self.key(value)

    def openapi(self) -> list[dict[str, Any]]:
        schema = {
            "type": "array",
            "items": {"type": "string", "enum": list(self._by_key)},
            "maxItems": len(self.bands),
        }
        return [self._parameter(self.name, schema, style="form", explode=True)]


class Sort(Param[str]):
    """A choice of orders: ``{key: (label, sort or [sorts])}``; the first is the default."""

    def __init__(
        self,
        options: Mapping[str, tuple[str, SortOrder | Sequence[SortOrder]]],
        *,
        name: str = "",
        help: str = "",
    ) -> None:
        self.labels = {key: label for key, (label, _) in options.items()}
        self.options = {
            key: (sorts,) if isinstance(sorts, SortOrder) else tuple(sorts)
            for key, (_, sorts) in options.items()
        }
        self.name = name
        self.help = help or "The order of the results."

    def convert(self, raw: Any) -> str:
        if raw not in self.options:
            raise ParamError(
                "invalid_choice",
                "Select a valid choice. %(value)s is not one of the available choices.",
                {"value": raw},
            )
        return raw

    def apply(self, search: "Search[Any]", value: str | None) -> "Search[Any]":
        key = value or next(iter(self.options), None)
        return search.order_by(*self.options[key]) if key else search

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(self.name, {"type": "string", "enum": list(self.options)})
        ]


@dataclass(frozen=True)
class PageRequest:
    number: int
    size: int


class Page(Param[PageRequest]):
    """Page number (``page``) and optionally page size (``size_param``).

    Paging stops at ``max_results`` (page x size), so deep pages can't make
    the backend scan arbitrarily far; use ``Cursor`` for that.
    """

    def __init__(
        self,
        *,
        size: int = 20,
        max_size: int = 100,
        size_param: str | None = None,
        max_results: int = MAX_RESULTS,
        name: str = "",
    ) -> None:
        self.size = size
        self.max_size = max_size
        self.size_param = size_param
        self.max_results = max_results
        self.name = name

    def keys(self) -> list[str]:
        return [self.name, *([self.size_param] if self.size_param else [])]

    def raw(self, data: QueryData) -> tuple[str, str]:
        size = _first(data.getlist(self.size_param)) if self.size_param else ""
        return _first(data.getlist(self.name)), size

    def is_empty(self, raw: Any) -> bool:
        return False  # always a page, the first by default

    def convert(self, raw: Any) -> PageRequest:
        number_raw, size_raw = raw
        number = self._positive(number_raw or "1", "invalid_page", "Invalid page.")
        size = self.size
        if size_raw:
            size = min(
                self._positive(size_raw, "invalid_size", "Invalid page size."),
                self.max_size,
            )
        if (number - 1) * size >= self.max_results:
            raise ParamError(
                "too_deep",
                "Page %(page)d is beyond the first %(limit)d results.",
                {"page": number, "limit": self.max_results},
            )
        return PageRequest(number, size)

    @staticmethod
    def _positive(raw: str, code: str, message: str) -> int:
        if not raw.isdigit() or int(raw) < 1:
            raise ParamError(code, message)
        return int(raw)

    def apply(self, search: "Search[Any]", value: PageRequest | None) -> "Search[Any]":
        value = value or PageRequest(1, self.size)
        return search.page(value.number, size=value.size)

    def openapi(self) -> list[dict[str, Any]]:
        parameters = [
            self._parameter(
                self.name, {"type": "integer", "minimum": 1}, description="Page number."
            )
        ]
        if self.size_param:
            parameters.append(
                self._parameter(
                    self.size_param,
                    {"type": "integer", "minimum": 1, "maximum": self.max_size},
                    description="Results per page.",
                )
            )
        return parameters


class Cursor(Param[str]):
    """Keyset pagination: ``cursor`` is the previous page's ``next_cursor``.

    ``snapshot=60`` pages over a point-in-time view kept open that many
    seconds between pages (``Search.snapshot()``; Elasticsearch and
    OpenSearch). Each first page opens one, so rate-limit the endpoint.
    """

    def __init__(
        self, *, size: int = 20, snapshot: int | None = None, name: str = ""
    ) -> None:
        self.size = size
        self.snapshot = snapshot
        self.name = name

    def convert(self, raw: Any) -> str:
        return str(raw)

    def apply(self, search: "Search[Any]", value: str | None) -> "Search[Any]":
        if self.snapshot is not None and not value:
            search = search.snapshot(keep_alive=self.snapshot)
        try:
            return search.page(1, size=self.size).after(value)
        except InvalidCursor as exc:
            raise ParamError("invalid_cursor", str(exc)) from exc

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(
                self.name,
                {"type": "string"},
                description="The cursor of the next page.",
            )
        ]


class SearchParams:
    """A set of parameters for searching ``Meta.index``; see the module docs."""

    params: ClassVar[dict[str, Param[Any]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        collected: dict[str, Param[Any]] = {}
        for base in reversed(cls.__mro__[1:]):
            collected.update(getattr(base, "params", {}))
        for name, value in vars(cls).items():
            if isinstance(value, Param):
                collected[name] = value
        cls.params = collected
        seen: dict[str, str] = {}
        for name, param in collected.items():
            for key in param.keys():
                if key in seen:
                    raise TypeError(
                        f"{cls.__name__}: {name} and {seen[key]} both read {key!r}."
                    )
                seen[key] = name

    @classmethod
    def index(cls) -> type["Index"]:
        index = getattr(getattr(cls, "Meta", None), "index", None)
        if index is None:
            raise TypeError(f"{cls.__name__} needs Meta.index.")
        return index

    @classmethod
    def parse(
        cls, data: QueryData | Mapping[str, Any] | None, *, strict: bool = False
    ) -> "ParsedParams":
        """Read and check request data; ``strict`` raises ``InvalidParams`` on errors."""
        query = as_query_data(data)
        values: dict[str, Any] = {}
        errors: dict[str, list[ParamError]] = {}
        for name, param in cls.params.items():
            try:
                values[name] = param.parse(query)
            except ParamError as error:
                errors[name] = [error]
        parsed = ParsedParams(cls, values, errors)
        if strict and errors:
            raise InvalidParams(errors)
        return parsed

    @classmethod
    def openapi(cls) -> list[dict[str, Any]]:
        """OpenAPI query parameter objects for every parameter."""
        return [spec for param in cls.params.values() for spec in param.openapi()]

    @classmethod
    def for_index(
        cls,
        index: type["Index"],
        *,
        facets: Sequence[str] | None = None,
        ranges: Sequence[str] | None = None,
        sorts: Sequence[str] | None = None,
        page: Page | None = None,
        buckets: Mapping[str, Sequence["Band | tuple[str, Any, Any]"]] | None = None,
    ) -> type[Self]:
        """Parameters generated from an index's fields.

        A ``q`` text parameter, a facet per facetable field, a range per
        filterable number or date field and a ``sort`` over the sortable
        fields; ``facets``, ``ranges`` and ``sorts`` limit them to the named
        fields, and ``page`` adds paging. ``buckets`` gives number or date
        fields named ranges (``{"rating": [("4 stars & up", 4, None)]}``),
        which replace that field's facet and range.
        """
        fields = index.public_fields()
        banded = dict(buckets or {})
        unknown = [name for name in banded if name not in fields]
        if unknown:
            raise ValueError(f"No field {', '.join(unknown)} on {index.__name__}.")

        def chosen(
            names: Sequence[str] | None, eligible: Callable[[Field[Any]], bool]
        ) -> Iterator[str]:
            return (
                name
                for name, declared in fields.items()
                if eligible(declared) and (names is None or name in names)
            )

        attrs: dict[str, Any] = {"q": Text()}
        for name, bands in banded.items():
            attrs[name] = Buckets(
                fields[name], bands, name=name, help=label_of(fields[name])
            )
        for name in chosen(
            facets,
            lambda f: f.facetable and hasattr(f, "terms") and f.name not in banded,
        ):
            attrs[name] = Facet(fields[name], help=label_of(fields[name]))
        for name in chosen(
            ranges,
            lambda f: (
                f.filterable
                and f.type_name in RANGED_TYPES
                and not isinstance(f, ListField)
                and f.name not in banded
            ),
        ):
            key = f"{name}_range" if name in attrs else name
            attrs[key] = Range(fields[name], name=key, help=label_of(fields[name]))
        options: dict[str, tuple[str, Any]] = {
            "": ("Default", ()),
            "relevance": ("Relevance", score.desc()),
        }
        for name in chosen(sorts, lambda f: f.sortable):
            up, down = sort_labels(fields[name])
            options[name] = (up, SortOrder(name))
            options[f"-{name}"] = (down, SortOrder(name, descending=True))
        attrs["sort"] = Sort(options)
        if page is not None:
            attrs["page"] = page
        attrs["Meta"] = type("Meta", (), {"index": index})
        return cast(type[Self], type(f"{index.__name__}Params", (cls,), attrs))


def pick_within(
    search: "Search[Any]",
    owner: Any,
    faceted: Iterable[str],
    chosen: Mapping[str, bool] | None = None,
) -> "Search[Any]":
    """``search`` with the nested fields whose facets pick within one
    element (``Search.pick_within``; see ``sift.query.picking``).

    It matters where a form has facets on two or more sub-fields of one
    nested field (``faceted`` names the form's facet fields). There, a
    visitor ticking "red" and "M" wants a red M variant, so that's the
    default; ``owner.Meta.pick_within`` (names of nested fields) decides
    instead when declared, and ``chosen`` (the admin's say, by name) over
    both.
    """
    declared = getattr(getattr(owner, "Meta", None), "pick_within", None)
    counts = picking.facets_per_nested(search.index, faceted)
    names = [
        name
        for name, count in counts.items()
        if count >= 2
        and (
            chosen[name]
            if chosen and name in chosen
            else (name in declared if declared is not None else True)
        )
    ]
    if not names:
        return search
    return search.pick_within(*(getattr(search.index, name) for name in names))


@dataclass
class ParsedParams:
    """Parsed request data: values, errors, and the search they make."""

    definition: type[SearchParams]
    values: dict[str, Any]
    errors: dict[str, list[ParamError]]

    @property
    def is_valid(self) -> bool:
        return not self.errors

    def search(self, search: "Search[Any] | None" = None) -> "Search[Any]":
        """Apply the valid values to ``search`` (default: ``Meta.index.search()``):
        pass the search your code scoped for the request (published only, the
        user's own), and the parameters narrow it further. Raises
        ``ParamError`` only for values that can't be checked before applying,
        like a forged cursor.
        """
        index = self.definition.index()
        search = search if search is not None else index.search()
        search = pick_within(
            search,
            self.definition,
            [
                param.field.name
                for param in self.definition.params.values()
                if isinstance(param, Facet)
            ],
        )
        # Paging last: a cursor is checked against the sort it continues.
        ordered = sorted(
            self.definition.params.items(),
            key=lambda item: isinstance(item[1], Page | Cursor),
        )
        for name, param in ordered:
            if name not in self.errors:
                search = param.apply(search, self.values.get(name))
        return search

    def facets(self, results: "Results[Any]") -> dict[str, list[dict[str, Any]]]:
        """Each facet parameter's buckets with labels, as JSON."""
        return {
            name: param.describe(results)
            for name, param in self.definition.params.items()
            if isinstance(param, Facet) and param.field.name in results.facets
        }

    def to_json(
        self, results: "Results[Any]", *, fields: Sequence[str] | None
    ) -> dict[str, Any]:
        """Results as JSON: hits limited to ``fields``, plus labelled facets.

        ``fields`` must be given (``None`` means every field), so a public
        endpoint never publishes internal fields by accident.
        """
        data = results.to_json(fields)
        data["facets"] = self.facets(results)
        # "Did you mean" when nothing was found and the backend can suggest.
        suggestion = results.suggest() if not results.total else None
        data["suggestion"] = suggestion.text if suggestion is not None else None
        data["errors"] = {
            name: [{"code": e.code, "message": str(e)} for e in errors]
            for name, errors in self.errors.items()
        }
        return data
