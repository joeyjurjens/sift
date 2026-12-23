"""Parameters choosing what a search finds: text, facet values, ranges,
named ranges and date ranges."""

import copy
import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Self

from python_sift.display import looks as looks_
from python_sift.exceptions import ConfigurationError, FieldError, ParamError
from python_sift.params.base import Param, QueryData, last_value
from python_sift.query.nodes import FieldBoost, UserQuery
from python_sift.results import Bucket
from python_sift.schema import periods
from python_sift.schema.fields import Field, Filterable, ListField, Ordered

if TYPE_CHECKING:
    from typing_extensions import TypeIs

    from python_sift.interpret import QueryFilters
    from python_sift.query.search import Search
    from python_sift.results import Results

MAX_TEXT_LENGTH = 200
MAX_SELECTED = 20
MAX_VALUE_LENGTH = 1024
"""Characters a facet value from a request may have."""
MAX_BOUND_LENGTH = 64
"""Characters a range's bound from a request may have."""
MAX_BANDS = 50


def can_range(declared: object) -> "TypeIs[Ordered[Any]]":
    """Whether ``declared`` holds one value with an order (a number or a
    date), as ranges and named ranges need."""
    return isinstance(declared, Ordered) and not isinstance(declared, ListField)


class Query(Param[str]):
    """Free text, matched by ``search.query()`` in ``fields`` (default: all searchable).

    ``syntax=True`` reads what people type into search boxes: quoted
    phrases, ``-exclusions`` and ``or`` (``sift.UserQuery``), with every
    other word required. ``profile`` names the search profile the text is
    read with (``python_sift.query.profiles``), instead of the index's ``main`` one.

    The last word also matches as the start of a word (``prefix_last``),
    because text from a search box may still be being typed: "trai" finds
    "train". Whole words rank first. ``prefix_last=False`` matches whole
    words only.

    ``extract`` turns phrases into filters first
    (``python_sift.interpret.QueryFilters``). When the text ends in such a
    phrase, the word before it is complete and only matches whole.
    """

    def __init__(
        self,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        max_length: int = MAX_TEXT_LENGTH,
        syntax: bool = False,
        profile: str | None = None,
        prefix_last: bool = True,
        min_prefix_length: int = 1,
        extract: "QueryFilters | None" = None,
        name: str = "",
        help: str = "",
    ) -> None:
        if fields is not None and profile is not None:
            raise ConfigurationError("Give fields= or profile=, not both.")
        self.profile = profile
        self.fields = fields
        self.max_length = max_length
        self.syntax = syntax
        self.prefix_last = prefix_last
        if type(min_prefix_length) is not int or min_prefix_length < 1:
            raise ConfigurationError("min_prefix_length must be a positive integer.")
        self.min_prefix_length = min_prefix_length
        self.extract = extract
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
        parsed = self.extract.parse(value) if self.extract is not None else None
        prefix_last = self.prefix_last
        if parsed is not None:
            search = search.filter(*(match.condition for match in parsed.matches))
            value = parsed.text
            prefix_last = prefix_last and not parsed.ends_in_match
        found = self._query(search, value, prefix_last)
        return replace(found, _interpretation=parsed)

    def _query(
        self, search: "Search[Any]", value: str, prefix_last: bool
    ) -> "Search[Any]":
        if not value:
            return search.query(None)
        if self.syntax:
            # Quotes, -exclusions and "or", as typed; see sift.query.syntax.
            boosts = tuple(
                item if isinstance(item, FieldBoost) else FieldBoost(item.name)
                for item in self.fields or ()
            )
            return search.query(
                UserQuery(value, fields=boosts, prefix_last=prefix_last),
                min_prefix_length=self.min_prefix_length,
            )
        return search.query(
            value,
            fields=self.fields,
            profile=self.profile,
            prefix_last=prefix_last,
            min_prefix_length=self.min_prefix_length,
        )

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(self.name, {"type": "string", "maxLength": self.max_length})
        ]


class Facet(Param[list[Any]]):
    """Facet values to select; the facet's counts come with the results.

    ``multi=True`` (the default) makes the facet disjunctive, so users can
    pick several values, at most ``max_selected``. ``looks`` say how values
    show: labels, colours, images (``python_sift.display.looks``); ``labels`` is short for
    a ``Labels`` look.
    """

    def __init__(
        self,
        field: Filterable[Any],
        *,
        multi: bool = True,
        size: int = 10,
        max_selected: int = MAX_SELECTED,
        labels: looks_.ValueLabels | None = None,
        name: str = "",
        help: str = "",
        looks: Sequence[looks_.Look] = (),
    ) -> None:
        if not isinstance(field, Filterable):
            raise FieldError(f"A facet needs a filterable field, not {field!r}.")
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
        try:
            if any(len(value) > MAX_VALUE_LENGTH for value in values):
                raise ValueError("too long")
            return list(dict.fromkeys(self.field.parse(value) for value in values))
        except (TypeError, ValueError) as exc:
            raise ParamError(
                "invalid_choice", "Select a valid choice: %(value)s.", {"value": values}
            ) from exc

    def apply(self, search: "Search[Any]", value: list[Any] | None) -> "Search[Any]":
        facet = self.field.terms(size=self.size, multi=self.multi)
        return search.facet(facet.select(*(value or ())))

    def key(self, value: Any) -> str:
        """The string a choice sends for ``value``, e.g. a checkbox's value."""
        return str(self.field.element.to_json(value))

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
        inner = self.field.element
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
            "items": self.field.json_schema,
            "maxItems": self.max_selected,
        }
        return [self._parameter(self.name, schema, style="form", explode=True)]


def _bound(declared: Field[Any] | Ordered[Any], raw: str) -> Any:
    if len(raw) > MAX_BOUND_LENGTH:
        raise ValueError("too long")
    return declared.parse(raw)


class Range(Param[tuple[Any, Any]]):
    """Lower and upper bounds (``<name>_min``, ``<name>_max``), both optional."""

    def __init__(self, field: Ordered[Any], *, name: str = "", help: str = "") -> None:
        if not can_range(field):
            raise FieldError(f"Range needs a number or date field, not {field!r}.")
        self.field = field
        self.name = name
        self.help = help

    def keys(self) -> list[str]:
        return [f"{self.name}_min", f"{self.name}_max"]

    def raw(self, data: QueryData) -> tuple[str, str]:
        lower, upper = self.keys()
        return last_value(data.getlist(lower)), last_value(data.getlist(upper))

    def is_empty(self, raw: Any) -> bool:
        return not any(raw)

    def convert(self, raw: Any) -> tuple[Any, Any]:
        lower, upper = (list(raw) + ["", ""])[:2]
        try:
            lowest, highest = (
                _bound(self.field, str(bound).strip())
                if bound not in ("", None)
                else None
                for bound in (lower, upper)
            )
        except (TypeError, ValueError) as exc:
            raise ParamError(
                "invalid", "Enter a valid %(type)s.", {"type": self.field.type_name}
            ) from exc
        if lowest is not None and highest is not None and lowest > highest:
            raise ParamError("inverted", "The minimum is above the maximum.")
        return lowest, highest

    def apply(
        self, search: "Search[Any]", value: tuple[Any, Any] | None
    ) -> "Search[Any]":
        return search.filter(self.field.range(*value)) if value else search

    def openapi(self) -> list[dict[str, Any]]:
        schema = self.field.json_schema
        return [
            self._parameter(
                key, schema, description=f"{self.help or self.name} ({end})"
            )
            for key, end in zip(self.keys(), ("minimum", "maximum"), strict=True)
        ]


class DateRange(Param[tuple[dt.date, dt.date]]):
    """A span of days (``<name>_from``, ``<name>_to``) asked of a period
    field (``sift.Period``): one period ``covers`` it (the default: free for
    the whole stay), ``overlaps`` it or lies ``within`` it. One day alone is
    a span of that day."""

    RELATIONS = ("covers", "overlaps", "within")

    def __init__(
        self,
        field: type[periods.Period],
        *,
        relation: Literal["covers", "overlaps", "within"] = "covers",
        name: str = "",
        help: str = "",
    ) -> None:
        if not (isinstance(field, type) and issubclass(field, periods.Period)):
            raise FieldError(
                f"params.DateRange needs a sift.Period field, not {field!r}."
            )
        if relation not in self.RELATIONS:
            raise ConfigurationError(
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
        return last_value(data.getlist(start)), last_value(data.getlist(end))

    def is_empty(self, raw: Any) -> bool:
        return not any(raw)

    def convert(self, raw: Any) -> tuple[dt.date, dt.date]:
        given = [str(day).strip() for day in (list(raw) + ["", ""])[:2]]
        try:
            days = [_bound(self.field.start, day) if day else None for day in given]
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
        schema = self.field.start.json_schema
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
        field: Ordered[Any],
        bands: Sequence["Band | tuple[str, Any, Any]"],
        *,
        multi: bool = True,
        name: str = "",
        help: str = "",
    ) -> None:
        if not can_range(field) or not isinstance(field, Filterable):
            raise FieldError(f"Buckets need a number or date field, not {field!r}.")
        built = tuple(band if isinstance(band, Band) else Band(*band) for band in bands)
        if not built or len(built) > MAX_BANDS:
            raise ConfigurationError(f"Give between 1 and {MAX_BANDS} bands.")
        for band in built:
            if (
                band.lower is not None
                and band.upper is not None
                and band.lower >= band.upper
            ):
                raise ConfigurationError(
                    f"{band.label!r} is empty: {band.lower!r} to {band.upper!r}."
                )
        if len({band.bounds for band in built}) != len(built):
            raise ConfigurationError("Two bands have the same bounds.")
        super().__init__(
            field,
            multi=multi,
            size=len(built),
            max_selected=len(built),
            name=name,
            help=help,
        )
        self.bands = built
        self._facet = field.ranges([band.bounds for band in built], multi=multi)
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
        return search.facet(self._facet.select(*(value or ())))

    def json_value(self, inner: Field[Any], value: Any) -> Any:
        return self.key(value)

    def openapi(self) -> list[dict[str, Any]]:
        schema = {
            "type": "array",
            "items": {"type": "string", "enum": list(self._by_key)},
            "maxItems": len(self.bands),
        }
        return [self._parameter(self.name, schema, style="form", explode=True)]
