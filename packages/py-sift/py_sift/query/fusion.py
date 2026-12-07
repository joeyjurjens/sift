"""Reciprocal rank fusion (RRF): one ranking from several, by position.

A hit at position ``rank`` (from 1) of a ranking weighted ``weight``
scores ``weight / (K + rank)``. Only positions count, so rankings whose
scores aren't comparable (text and vector, two indexes, two engines) merge
fairly. Hybrid search and multi-search both fuse this way.
"""

from collections.abc import Iterable, Iterator

K = 60
"""Damps the lead of the top positions; 60 is the value the RRF paper found
works well across collections."""

MAX_WINDOW = 1000
"""Hits each ranking fetches at most: pages past it can't be filled."""


def window(page: int, page_size: int) -> int:
    """How many hits each ranking fetches to fill page ``page``: every hit
    up to its end, since any of them may fuse onto it."""
    return min(MAX_WINDOW, page * page_size)


def ranked[T](hits: Iterable[T], weight: float = 1.0) -> Iterator[tuple[T, float]]:
    """Each of ``hits``, in their order, with its fused score."""
    for rank, hit in enumerate(hits, start=1):
        yield hit, weight / (K + rank)
