from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec

SCORE = "_score"


@dataclass(frozen=True)
class Sort:
    field: str
    descending: bool = False
    origin: tuple[float, float] | None = None
    """For geo fields: sort by distance from this (lat, lon) instead of by value."""


class _ScoreRef:
    """Stand-in for relevance in ``order_by``, e.g. ``order_by(score.desc())``."""

    def asc(self) -> Sort:
        return Sort(SCORE)

    def desc(self) -> Sort:
        return Sort(SCORE, descending=True)


score = _ScoreRef()


def by_score(spec: "SearchSpec") -> bool:
    """Whether hits rank by score when no sort is given: a text query scores
    them, and so do boosts alone. Their cursors then carry the score."""
    return spec.query is not None or bool(spec.boosts)
