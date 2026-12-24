"""Reciprocal rank fusion (RRF): one ranking from several, by position.

A hit at position ``rank`` (from 1) of a ranking weighted ``weight``
scores ``weight / (K + rank)``. Only positions count, so rankings whose
scores aren't comparable (text and vector, two indexes, two engines) merge
fairly. Hybrid search and multi-search both fuse this way.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator

K = 60
"""Damps the lead of the top positions; 60 is the value the RRF paper found
works well across collections."""


def ranked[T](
    hits: Iterable[T], weight: float = 1.0, *, offset: int = 0
) -> Iterator[tuple[T, float]]:
    """Each of ``hits``, in their order, with its fused score."""
    for rank, hit in enumerate(hits, start=offset + 1):
        yield hit, weight / (K + rank)


def slices(
    weights: tuple[float, ...], totals: tuple[int, ...], start: int, stop: int
) -> tuple[range, ...]:
    """The zero-based slice of each ranking on a page of a multi-search.

    Unlike hybrid search, every hit belongs to just one ranking. Its position
    in the merge is its own offset plus the number ahead in the other rankings.
    Both that position and each ranking's scores are monotone, so neither
    finding the page boundaries nor counting needs to walk the preceding hits.
    """
    ranks = tuple(range(1, min(total, stop) + 1) for total in totals)

    def position(source: int, rank: int) -> int:
        target = -weights[source] / (K + rank)
        ahead = rank - 1
        for other, candidates in enumerate(ranks):
            if other == source:
                continue
            # Compare actual scores rather than inverting the formula and
            # rounding. Ties favour the lower search index.
            count = bisect_right if other < source else bisect_left
            ahead += count(candidates, target, key=lambda r: -weights[other] / (K + r))
        return ahead

    def cut(source: int, boundary: int) -> int:
        if boundary == 0:
            return 0
        return bisect_left(
            ranks[source], boundary, key=lambda rank: position(source, rank)
        )

    return tuple(range(cut(i, start), cut(i, stop)) for i in range(len(ranks)))
