from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, ClassVar, Self

from sift.backends.features import Feature


class CalendarInterval(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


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
    """

    requires = Feature.FACET_RANGES
    ranges: tuple[tuple[Any, Any], ...] = ()
    stats: bool = False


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
