from dataclasses import dataclass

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
