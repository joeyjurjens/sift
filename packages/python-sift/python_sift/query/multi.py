"""Searching several indexes at once, e.g. a site-wide search box.

Each search runs as usual, on its own backend, with its own filters and
facets. The hits are merged by reciprocal rank fusion
(``python_sift.query.fusion``): a hit at position ``r`` of search ``i`` scores
``weight_i / (K + r)``. Fusion uses positions only, because scores from
different indexes (or engines) aren't comparable.

The first page of each search gives us totals and facets. Ranks alone
then tell us which other pages to fetch, even far into the results.
"""

import asyncio
import math
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Self

from python_sift.backends.base.steps import Steps, arun, run
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.query import fusion, minimum, picking, rewrite
from python_sift.query.nodes import Hybrid, Nearest, NearestText, Pinned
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
    """Each search's first page: facets, totals, raw responses."""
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
        return max(1, -(-self.total // self.page_size))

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
        if any(not math.isfinite(weight) or weight <= 0 for weight in self.weights):
            raise ValueError("Search weights must be positive and finite.")
        if any(search.spec.after is not None for search in self.searches):
            raise InvalidSearch(
                "Multi-searches page by number, not by cursor; use page() on "
                "the MultiSearch instead of after() on its searches."
            )
        if any(search.spec.snapshot is not None for search in self.searches):
            raise InvalidSearch(
                "Multi-searches page by number; drop snapshot() on their searches."
            )
        if self.page_number < 1:
            raise ValueError("Page numbers start at 1.")
        if self.page_size < 1:
            raise ValueError("Page size must be positive.")
        if self.page_number * self.page_size > sys.maxsize:
            raise InvalidSearch(
                f"Multi-search pages must end at or before {sys.maxsize}."
            )

    def page(self, number: int, size: int | None = None) -> Self:
        return replace(
            self, page_number=number, page_size=self.page_size if size is None else size
        )

    def execute(self) -> MultiResults:
        return run(self._search())

    async def aexecute(self) -> MultiResults:
        return await arun(self._search())

    def _search(self) -> Steps[MultiResults]:
        try:
            return (yield from self._attempt())
        except _CachedConflict:
            # A stale total can shift every search's share of the page.
            fresh = replace(self, searches=tuple(s.cache(False) for s in self.searches))
            return (yield from fresh._attempt())

    def _first_pages(self) -> Iterator["Search[Any]"]:
        for search in self.searches:
            limits = search.get_backend().features.limits
            size = limits.page_size(self.page_size)
            yield search.page(1, size=min(size, limits.max_total_hits or size))

    def _attempt(self) -> Steps[MultiResults]:
        parts = yield _Batch(tuple(self._first_pages()))
        rankings = [
            _Ranking(search, part)
            for search, part in zip(self.searches, parts, strict=True)
        ]
        weights = self.weights or (1.0,) * len(rankings)
        start = (self.page_number - 1) * self.page_size
        stop = start + self.page_size
        while True:
            # A short last page can reveal the end of an estimated ranking.
            # Replan with that length, reusing any hits already fetched.
            totals = tuple(r.length(stop) for r in rankings)
            if not start and all(part.page_size >= stop for part in parts):
                ranges = tuple(range(len(part)) for part in parts)
            else:
                ranges = fusion.slices(weights, totals, start, stop)
            pending = [
                (ranking, ranking.requests(needed))
                for ranking, needed in zip(rankings, ranges, strict=True)
            ]
            while totals == tuple(r.length(stop) for r in rankings):
                batch = [
                    (ranking, page)
                    for ranking, pages in pending
                    if (page := next(pages, None)) is not None
                ]
                if not batch:
                    return self._fuse(rankings, ranges, weights)
                results = yield _Batch(tuple(page for _, page in batch))
                for (ranking, _), page in zip(batch, results, strict=True):
                    ranking.add(page)

    def _fuse(
        self,
        rankings: list["_Ranking"],
        ranges: tuple[range, ...],
        weights: tuple[float, ...],
    ) -> MultiResults:
        scored = []
        for source, ranking in enumerate(rankings):
            needed = ranges[source]
            hits = (ranking.hits[i] for i in needed)
            scored.extend(
                MultiHit(ranking.first.index, hit, score, source)
                for hit, score in fusion.ranked(
                    hits, weights[source], offset=needed.start
                )
            )
        scored.sort(key=lambda hit: (-hit.score, hit.search))
        return MultiResults(
            hits=tuple(scored[: self.page_size]),
            parts=tuple(r.part() for r in rankings),
            page=self.page_number,
            page_size=self.page_size,
        )


@dataclass(frozen=True)
class _Batch:
    searches: tuple["Search[Any]", ...]

    def run(self) -> tuple[Results[Any], ...]:
        return tuple(search.execute() for search in self.searches)

    async def arun(self) -> tuple[Results[Any], ...]:
        return tuple(await asyncio.gather(*(s.aexecute() for s in self.searches)))


class _CachedConflict(UnsupportedFeature):
    pass


def _hits_only(search: "Search[Any]", first: Results[Any]) -> "Search[Any]":
    spec = search.spec
    if (
        not spec.facets
        or spec.native
        or rewrite.resolvers
        or (spec.rewrite and rewrite.rewriters)
    ):
        return search
    selections = picking.selection_filters(spec)
    if selections and (
        minimum.needed(search.get_backend(), first.spec)
        or (
            spec.query is not None
            and any(
                isinstance(node, Hybrid | Nearest | NearestText)
                for node in spec.query.walk()
            )
        )
    ):
        # A filter can change the candidates before ranking, whereas a facet
        # selection can narrow the results after ranking.
        return search
    return search._with(filters=(*spec.filters, *selections), facets=(), pick_within=())


class _Ranking:
    """Only the ranks fetched for this page, and what they prove about the end."""

    def __init__(self, search: "Search[Any]", first: Results[Any]) -> None:
        self.search = _hits_only(search, first)
        self.first = first
        self.hits: dict[int, Hit[Any]] = {}
        self.positions: dict[str, int] = {}
        self.cached = False
        self.seen = 0
        self.empty: int | None = None
        self.total = first.total if first.total_is_exact else None
        self.highest_estimate = first.total
        query = first.spec.query
        if isinstance(query, Pinned):
            query = query.query
        self.nearest = isinstance(query, Nearest | NearestText)
        # k may be per shard. Only the engine's pages can prove the end.
        self.add(first)

    def length(self, stop: int) -> int:
        return self.total if self.total is not None else stop

    def part(self) -> Results[Any]:
        total = (
            self.total if self.total is not None else max(self.seen, self.first.total)
        )
        if total != self.first.total:
            return replace(self.first, total=total)
        return self.first

    def _conflict(self) -> UnsupportedFeature:
        error = _CachedConflict if self.cached else UnsupportedFeature
        return error(
            "multi-search paging with incomplete hits or changing totals",
            backend=self.search.backend_alias,
            hint="Narrow the search or try again.",
        )

    def _check_group_estimate(self, page: Results[Any], end: int) -> None:
        # Typesense can raise its estimate to the number of groups reached.
        # An empty page reaches them all; binary search can then probe a
        # shallower page with a smaller estimate, but never a larger one.
        if (
            self.search.get_backend().family != "typesense"
            or self.highest_estimate < self.seen
            or (self.empty is not None and page.total > self.highest_estimate)
        ):
            raise self._conflict()
        if page.hits:
            if page.total != max(self.first.total, end):
                raise self._conflict()
        elif not self.highest_estimate <= page.total <= end:
            raise self._conflict()
        self.highest_estimate = max(self.highest_estimate, page.total)

    def add(self, page: Results[Any]) -> None:
        self.cached |= page.from_cache
        offset = (page.page - 1) * page.page_size
        end = offset + len(page)
        raw = page.raw if isinstance(page.raw, list) else [page.raw]
        estimated_groups = page.spec.collapse is not None and not page.total_is_exact
        if (
            page.total_is_exact != self.first.total_is_exact
            or len(page) > page.page_size
            or any(isinstance(item, dict) and item.get("search_cutoff") for item in raw)
            or (self.total is not None and end > self.total and page.hits)
        ):
            raise self._conflict()
        if page.total != self.first.total or self.highest_estimate != self.first.total:
            # A stale deeper page can look exactly like estimate growth.
            if self.cached or not estimated_groups:
                raise self._conflict()
            self._check_group_estimate(page, end)
        for i, hit in enumerate(page, offset):
            if (
                self.hits.setdefault(i, hit).id != hit.id
                or self.positions.setdefault(hit.id, i) != i
            ):
                raise self._conflict()
        if page.hits:
            self.seen = max(self.seen, end)
        if len(page) < page.page_size:
            # Collapsed totals can be estimates. A vector total can count
            # eligible documents, not just the returned neighbours.
            if self.nearest or estimated_groups:
                self.empty = end
            elif self.total != end:
                raise self._conflict()
        if self.empty is not None:
            if self.empty < self.seen:
                raise self._conflict()
            if self.empty == self.seen:
                self.total = self.seen

    def requests(self, needed: range) -> Iterator["Search[Any]"]:
        limit = self.search.get_backend().features.limits.max_total_hits
        start = needed.start
        if (
            not needed
            and needed.stop > self.seen
            and (self.total is None or self.nearest)
        ):
            # Even a ranking with no hits on the page can shift its start.
            start -= 1
        size = min(self.first.page_size, needed.stop - start)
        while start < needed.stop:
            if start in self.hits:
                start += 1
                continue
            if limit is not None:
                if start >= limit:
                    raise UnsupportedFeature(
                        f"multi-search results beyond {limit} hits in one search",
                        backend=self.search.backend_alias,
                        hint="Narrow that search or increase the engine's paging limit.",
                    )
                size = min(size, limit - start)
            yield self.search.page(start // size + 1, size=size)
            # An empty page beyond the last observed hit only gives an
            # upper bound. Find the end without walking the intervening pages.
            while self.empty is not None and self.seen < self.empty:
                yield self.search.page((self.seen + self.empty) // 2 + 1, size=1)
