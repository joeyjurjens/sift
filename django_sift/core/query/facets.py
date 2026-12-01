from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, ClassVar, Self

from django_sift.core.backends.features import Feature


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
class Bucket:
    value: Any
    count: int
    selected: bool = False


@dataclass(frozen=True)
class FacetResult:
    field: str
    buckets: tuple[Bucket, ...]
