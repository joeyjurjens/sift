from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from python_sift.backends.base.steps import Steps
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


def merge_order(
    ids: Sequence[str],
    size: int,
    order: Callable[[tuple[str, ...]], "Steps[list[str]]"],
) -> "Steps[list[str] | None]":
    """Order ids using only the engine's comparisons. None means a run changed."""
    if size < 2:
        raise ValueError("Comparing two ids requires a batch size of at least two.")
    runs = []
    for batch in batched(ids, size):
        run = yield from order(batch)
        if len(run) != len(batch) or set(run) != set(batch):
            return None
        runs.append(run)
    if not runs:
        return []
    while len(runs) > 1:
        merged = []
        for pair in batched(runs, 2):
            if len(pair) == 1:
                merged.append(pair[0])
                continue
            left, right = pair
            i = j = 0
            result = []
            while i < len(left) and j < len(right):
                # Until either prefix runs out, no unseen id can come first.
                a = left[i : i + size // 2]
                b = right[j : j + size - len(a)]
                prefix = yield from order((*a, *b))
                first = set(a)
                if [key for key in prefix if key in first] != a or [
                    key for key in prefix if key not in first
                ] != b:
                    return None
                for key in prefix:
                    result.append(key)
                    if key in first:
                        i += 1
                    else:
                        j += 1
                    if key == a[-1] or key == b[-1]:
                        break
            merged.append([*result, *left[i:], *right[j:]])
        runs = merged
    return runs[0]
