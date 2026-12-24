"""Facets a search asks for: value counts, histograms, ranges and stats,
and the filters their selections make. What they count is in
``python_sift.results`` (``FacetResult``, ``Bucket``, ``Stats``)."""

import datetime as dt
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Self

from python_sift.backends.base.features import Feature
from python_sift.exceptions import InvalidSearch
from python_sift.query.nodes import (
    AnyOf,
    Exists,
    Hybrid,
    Nearest,
    NearestText,
    Node,
    Or,
    Range,
)

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec

FACET_SCAN = 1000
"""Batch size for facet value lookups and ``pick_within`` counts."""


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

    def bounds_for(self, kind: str) -> Iterator[tuple[Any, Any]]:
        """Bounds to send to an engine, keeping the original pairs as labels."""
        for lower, upper in self.ranges:
            node = Range(self.field, gte=lower, lt=upper).for_type(kind)
            yield node.gte, node.lt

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
        # Both edges must match the same element of a list.
        parts = [
            Exists(self.field)
            if lower is None and upper is None
            else Range(self.field, gte=lower, lt=upper)
            for lower, upper in self.selected
        ]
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
class ConditionsFacet(Facet):
    """How many matches also meet each of ``conditions``, which are filters.
    A bucket's value is the condition's position. sift asks for these itself,
    to count what an engine's own facets can't (``python_sift.query.picking``)."""

    requires = Feature.FACET_TERMS
    conditions: tuple[Node, ...] = ()


@dataclass(frozen=True)
class StatsFacet(Facet):
    """The field's minimum and maximum over the matching documents (``FacetResult.stats``),
    e.g. for a range slider."""

    requires = Feature.FACET_STATS


def uncounted(spec: "SearchSpec") -> "SearchSpec":
    """Fetch further batches without recounting facets where safe."""
    if spec.native or not spec.facets:
        # A hook may read or change the part of the request facets make.
        return spec
    if spec.query is not None and any(
        isinstance(node, Nearest | NearestText | Hybrid) for node in spec.query.walk()
    ):
        # Filters narrow the candidates the nearest are picked from, while
        # a facet's selection can narrow the nearest themselves.
        chosen = tuple(f for f in spec.facets if selection_filters((f,)))
        return replace(spec, facets=chosen)
    return replace(
        spec, facets=(), filters=(*spec.filters, *selection_filters(spec.facets))
    )


def one_per_field(earlier: Facet | None, later: Facet) -> Facet:
    """The one facet a field keeps when ``later`` is asked for after
    ``earlier``: results hold one per field. Another of the same kind
    replaces it, ranges and stats join into ranges with stats, and other
    kinds can't share a field."""
    if earlier is None or type(earlier) is type(later):
        return later
    pair = {type(earlier), type(later)}
    if pair == {RangeFacet, StatsFacet}:
        ranges = earlier if isinstance(earlier, RangeFacet) else later
        assert isinstance(ranges, RangeFacet)
        return replace(ranges, stats=True)
    raise InvalidSearch(
        f"{later.field!r} already has a {_kind(earlier)} facet; a search counts "
        f"one facet per field, so it can't add a {_kind(later)} facet too. "
        "Facet the field once, or facet a variant of it."
    )


def _kind(facet: Facet) -> str:
    return type(facet).__name__.removesuffix("Facet").lower()
