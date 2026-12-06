"""Searching several indexes at once, e.g. a site-wide search box.

Each search runs as usual, on its own backend, with its own filters and
facets. The hits are merged by reciprocal rank fusion: a hit at position
``r`` of search ``i`` scores ``weight_i / (K + r)``. Fusion uses positions
only, because scores from different indexes (or engines) aren't comparable.

To fill page ``n`` of size ``s``, each search fetches its first ``n * s``
hits (at most ``MAX_WINDOW``), so deep pages cost more; ``total`` adds up
the searches' totals.
"""

import asyncio
import copy
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

from sift.results import Hit, Results

if TYPE_CHECKING:
    from sift.query.search import Search
    from sift.schema.index import Index

K = 60
MAX_WINDOW = 1000


@dataclass(frozen=True)
class MultiHit:
    """A hit and the index it came from."""

    index: type["Index"]
    hit: Hit[Any]
    score: float
    """The fused score (higher is better); ``hit.score`` keeps the engine's."""
    search: int
    """Which of the searches found it (its position in ``MultiSearch``)."""

    @property
    def id(self) -> str:
        return self.hit.id

    @property
    def doc(self) -> Any:
        return self.hit.doc

    @property
    def highlights(self) -> Any:
        return self.hit.highlights

    def to_json(self, fields: Sequence[str] | None = None) -> dict[str, Any]:
        data = self.hit.to_json(fields)
        return {**data, "index": self.index._meta.name, "score": self.score}


@dataclass(frozen=True)
class MultiResults:
    hits: tuple[MultiHit, ...]
    parts: tuple[Results[Any], ...]
    """Each search's own results: facets, totals, raw responses."""
    page: int
    page_size: int

    def __iter__(self) -> Iterator[MultiHit]:
        return iter(self.hits)

    def __len__(self) -> int:
        return len(self.hits)

    @property
    def total(self) -> int:
        return sum(part.total for part in self.parts)

    @property
    def total_is_exact(self) -> bool:
        return all(part.total_is_exact for part in self.parts)

    @property
    def num_pages(self) -> int:
        return max(1, -(-min(self.total, MAX_WINDOW) // self.page_size))

    def to_json(self, fields: dict[str, Sequence[str]]) -> dict[str, Any]:
        """Hits and totals as JSON; ``fields`` names the fields to publish per index."""
        return {
            "total": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "num_pages": self.num_pages,
            "hits": [
                hit.to_json(fields.get(hit.index._meta.name, ())) for hit in self.hits
            ],
            "totals": {part.index._meta.name: part.total for part in self.parts},
        }


class MultiSearch:
    """Several searches, run together and merged into one ranked list.

    ``weights`` (one per search, default 1) favour some searches over others
    in the merge. Each search keeps its own backend, filters and facets.
    Like ``Search``, it's immutable: ``page()`` returns a new one.
    """

    def __init__(
        self, *searches: "Search[Any]", weights: Sequence[float] | None = None
    ) -> None:
        if not searches:
            raise ValueError("Give at least one search.")
        if weights is not None and len(weights) != len(searches):
            raise ValueError("Give one weight per search.")
        if any(search.spec.after is not None for search in searches):
            raise ValueError("Multi-searches page by number, not by cursor.")
        self.searches = tuple(searches)
        self.weights = tuple(weights or [1.0] * len(searches))
        self.number = 1
        self.size = 20

    def page(self, number: int, size: int | None = None) -> Self:
        if number < 1:
            raise ValueError("Page numbers start at 1.")
        size = self.size if size is None else size
        if (number - 1) * size >= MAX_WINDOW:
            raise ValueError(f"Multi-search pages stop at the first {MAX_WINDOW} hits.")
        paged = copy.copy(self)
        paged.number, paged.size = number, size
        return paged

    def _windows(self) -> list["Search[Any]"]:
        window = min(MAX_WINDOW, self.number * self.size)
        return [search.page(1, size=window) for search in self.searches]

    def execute(self) -> MultiResults:
        return self._fuse(tuple(search.execute() for search in self._windows()))

    async def aexecute(self) -> MultiResults:
        parts = await asyncio.gather(*(search.aexecute() for search in self._windows()))
        return self._fuse(tuple(parts))

    def _fuse(self, parts: tuple[Results[Any], ...]) -> MultiResults:
        scored = []
        for position, (part, weight) in enumerate(
            zip(parts, self.weights, strict=True)
        ):
            for rank, hit in enumerate(part.hits, start=1):
                scored.append(MultiHit(part.index, hit, weight / (K + rank), position))
        scored.sort(key=lambda hit: (-hit.score, hit.search, hit.id))
        start = (self.number - 1) * self.size
        return MultiResults(
            hits=tuple(scored[start : start + self.size]),
            parts=parts,
            page=self.number,
            page_size=self.size,
        )
