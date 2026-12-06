import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, ClassVar, Self

from sift.backends.base.features import Feature
from sift.query.nodes import And, AnyOf, Compare, Comparison, Exists, Node, Or


class CalendarInterval(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"

    def start(self, day: dt.date) -> dt.date:
        """The first day of the period ``day`` falls in; weeks start on Monday."""
        match self:
            case CalendarInterval.WEEK:
                return day - dt.timedelta(days=day.weekday())
            case CalendarInterval.MONTH:
                return day.replace(day=1)
            case CalendarInterval.YEAR:
                return day.replace(month=1, day=1)
        return day

    def following(self, start: dt.date) -> dt.date:
        """The first day of the period after the one starting on ``start``."""
        match self:
            case CalendarInterval.WEEK:
                return start + dt.timedelta(days=7)
            case CalendarInterval.MONTH:
                return (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
            case CalendarInterval.YEAR:
                return start.replace(year=start.year + 1)
        return start + dt.timedelta(days=1)


@dataclass(frozen=True)
class Facet:
    requires: ClassVar[Feature]
    field: str


@dataclass(frozen=True)
class TermsFacet(Facet):
    """Value counts for a field.

    With ``multi=True`` the facet is disjunctive: its own selection narrows
    the hits but not its own counts, so users can pick several values.
    """

    requires = Feature.FACET_TERMS
    size: int = 10
    multi: bool = False
    selected: tuple[Any, ...] = ()

    def select(self, *values: Any) -> Self:
        return replace(self, selected=tuple(values))

    def selection(self) -> "Node | None":
        """The filter the selected values make: any one of them."""
        return AnyOf(self.field, self.selected) if self.selected else None


@dataclass(frozen=True)
class HistogramFacet(Facet):
    """Bucketed counts: a numeric width, or a calendar unit for dates."""

    requires = Feature.FACET_HISTOGRAM
    interval: float | CalendarInterval


@dataclass(frozen=True)
class RangeFacet(Facet):
    """Counts per range, each ``(lower, upper)``: lower inclusive, upper
    exclusive, ``None`` for open ends, e.g. ``[(None, 50), (50, 100), (100,
    None)]``. A bucket's value is its ``(lower, upper)`` pair. With
    ``stats=True`` the result also has the field's minimum and maximum.

    ``select()`` picks ranges: hits must fall in one of them. With
    ``multi=True`` the selection doesn't narrow the facet's own counts, so
    users can pick several ranges, like a multi-select terms facet.
    """

    requires = Feature.FACET_RANGES
    ranges: tuple[tuple[Any, Any], ...] = ()
    stats: bool = False
    multi: bool = False
    selected: tuple[tuple[Any, Any], ...] = ()

    def select(self, *ranges: tuple[Any, Any]) -> Self:
        chosen = tuple((lower, upper) for lower, upper in ranges)
        unknown = [bounds for bounds in chosen if bounds not in self.ranges]
        if unknown:
            raise ValueError(f"Not one of the facet's ranges: {unknown!r}.")
        return replace(self, selected=chosen)

    def selection(self) -> "Node | None":
        """The filter the selected ranges make: in any one of them."""
        if not self.selected:
            return None
        parts = []
        for lower, upper in self.selected:
            bounds: list[Node] = []
            if lower is not None:
                bounds.append(Compare(self.field, Comparison.GTE, lower))
            if upper is not None:
                bounds.append(Compare(self.field, Comparison.LT, upper))
            if not bounds:  # open at both ends: any value
                parts.append(Exists(self.field))
            else:
                parts.append(bounds[0] if len(bounds) == 1 else And(tuple(bounds)))
        return parts[0] if len(parts) == 1 else Or(tuple(parts))


def selection_filters(
    facets: Iterable[Facet], *, leaving_out: str | None = None
) -> tuple[Node, ...]:
    """The filters the facets' selections make, except the facet on
    ``leaving_out`` (counting a facet's own values leaves its selection out,
    so they stay pickable). For searches that run without the facets
    themselves, whose selections would otherwise be lost."""
    found: list[Node] = []
    for facet in facets:
        if facet.field == leaving_out or not isinstance(facet, TermsFacet | RangeFacet):
            continue
        selection = facet.selection()
        if selection is not None:
            found.append(selection)
    return tuple(found)


@dataclass(frozen=True)
class StatsFacet(Facet):
    """The field's minimum and maximum over the matching documents (``FacetResult.stats``),
    e.g. for a range slider."""

    requires = Feature.FACET_STATS


@dataclass(frozen=True)
class Stats:
    min: Any
    max: Any


@dataclass(frozen=True)
class Bucket:
    value: Any
    count: int
    selected: bool = False


@dataclass(frozen=True)
class FacetResult:
    field: str
    buckets: tuple[Bucket, ...]
    stats: Stats | None = None
    """Minimum and maximum, for ``StatsFacet`` and ``RangeFacet(stats=True)``;
    ``Stats(None, None)`` when no matching document has a value."""


TEXT_TYPES = frozenset({"text", "keyword"})
"""Field types engines can search facet values of natively."""


def value_matches(value: object, prefix: str) -> bool:
    """Whether a facet value has a word starting with ``prefix`` (ignoring case)."""
    import re

    text = str(value).lower()
    prefix = prefix.lower()
    return text.startswith(prefix) or any(
        word.startswith(prefix) for word in re.findall(r"\w+", text)
    )
