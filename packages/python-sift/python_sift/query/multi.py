"""Searching several indexes at once, e.g. a site-wide search box.

Each search runs as usual, on its own backend, with its own filters and
facets. The hits are merged by reciprocal rank fusion
(``python_sift.query.fusion``): a hit at position ``r`` of search ``i`` scores
``weight_i / (K + r)``. Fusion uses positions only, because scores from
different indexes (or engines) aren't comparable.

To fill page ``n`` of size ``s``, each search fetches its first ``n * s``
hits (at most ``fusion.MAX_WINDOW``), so deep pages cost more; ``total``
adds up the searches' totals.
"""

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Self

from python_sift.exceptions import InvalidSearch
from python_sift.query import fusion
from python_sift.results import Highlights, Hit, Results

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.schema.index import Index


@dataclass(frozen=True)
class MultiHit:
    """A hit and the index it came from."""

    index: type["Index"]
    hit: Hit["Index"]
    score: float
    """The fused score (higher is better); ``hit.score`` keeps the engine's."""
    search: int
    """Which of the searches found it (its position in ``MultiSearch``)."""

    @property
    def id(self) -> str:
        return self.hit.id

    @property
    def doc(self) -> "Index":
        """The document, as its own index's type (check ``index`` to tell)."""
        return self.hit.doc

    @property
    def highlights(self) -> Highlights:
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
        return max(1, -(-min(self.total, fusion.MAX_WINDOW) // self.page_size))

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


@dataclass(frozen=True)
class MultiSearch:
    """Several searches, run together and merged into one ranked list.

    ``weights`` (one per search; empty is 1 each) favour some searches over
    others in the merge. Each search keeps its own backend, filters and
    facets. Like ``Search``, it's immutable: ``page()`` returns a new one.
    """

    searches: tuple["Search[Any]", ...]
    weights: tuple[float, ...] = ()
    page_number: int = 1
    page_size: int = 20

    def __post_init__(self) -> None:
        if not self.searches:
            raise ValueError("Give at least one search.")
        if self.weights and len(self.weights) != len(self.searches):
            raise ValueError("Give one weight per search.")
        if any(search.spec.after is not None for search in self.searches):
            raise InvalidSearch(
                "Multi-searches page by number, not by cursor; use page() on "
                "the MultiSearch instead of after() on its searches."
            )
        if self.page_number < 1:
            raise ValueError("Page numbers start at 1.")
        if (self.page_number - 1) * self.page_size >= fusion.MAX_WINDOW:
            raise InvalidSearch(
                f"Multi-search pages stop at the first {fusion.MAX_WINDOW} hits."
            )

    def page(self, number: int, size: int | None = None) -> Self:
        return replace(self, page_number=number, page_size=size or self.page_size)

    def execute(self) -> MultiResults:
        return self._fuse(tuple(search.execute() for search in self._windows()))

    async def aexecute(self) -> MultiResults:
        parts = await asyncio.gather(*(search.aexecute() for search in self._windows()))
        return self._fuse(tuple(parts))

    def _windows(self) -> list["Search[Any]"]:
        window = fusion.window(self.page_number, self.page_size)
        return [search.page(1, size=window) for search in self.searches]

    def _fuse(self, parts: tuple[Results[Any], ...]) -> MultiResults:
        weights = self.weights or (1.0,) * len(parts)
        scored = [
            MultiHit(part.index, hit, score, position)
            for position, (part, weight) in enumerate(zip(parts, weights, strict=True))
            for hit, score in fusion.ranked(part.hits, weight)
        ]
        scored.sort(key=lambda hit: (-hit.score, hit.search, hit.id))
        start = (self.page_number - 1) * self.page_size
        return MultiResults(
            hits=tuple(scored[start : start + self.page_size]),
            parts=parts,
            page=self.page_number,
            page_size=self.page_size,
        )
