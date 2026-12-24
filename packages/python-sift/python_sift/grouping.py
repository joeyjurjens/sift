"""Grouped and diversified results, from the complete ranking of a search.

``group_hits()`` shows the best hits of each value of a field, with exact
totals. ``diversify()`` keeps a flat list, but lets the values take turns.
``Search.collapse()`` is the faster choice for just the best hit per value,
since the engine does it.

A group's total and the place of a hit in the rotation depend on every
match, so all of them are fetched, in batches, for each page. A search
whose matches can't all be fetched raises ``UnsupportedFeature``: groups
made of part of them would look right and be wrong.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from heapq import heapify, heappop, heappush
from itertools import islice
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.query import hybrid, localize, minimum, picking, relax, rerank
from python_sift.query.facets import selection_filters
from python_sift.query.nodes import Hybrid, Nearest, NearestText, Pinned
from python_sift.results import Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import Search, SearchSpec
    from python_sift.schema.fields import Field
    from python_sift.schema.index import Index

MAX_HITS = 10_000
"""Matches grouped at most, which bounds what one page costs."""
BATCH = 1000
"""Hits asked for at a time, where the engine allows pages that large."""


@dataclass(frozen=True)
class Group[I: "Index"]:
    value: Any
    """The hits' value of the field; ``None`` for a document without one,
    which is a group of its own."""
    hits: tuple[Hit[I], ...]
    """The best hits, in the search's order."""
    total: int
    """All matches with this value, shown or not."""


@dataclass(frozen=True)
class GroupedResults[I: "Index"]:
    """One page of groups, ordered by their best hits."""

    groups: tuple[Group[I], ...]
    total: int
    """The number of groups, on all pages."""
    results: Results[I]
    """The shown hits of all groups, with what the search gives besides
    them: facets, ``suggest()``, ``objects()``. Its ``total`` and pages
    count documents; page with the properties here."""

    def __iter__(self) -> Iterator[Group[I]]:
        return iter(self.groups)

    def __len__(self) -> int:
        return len(self.groups)

    @property
    def page(self) -> int:
        return self.results.page

    @property
    def page_size(self) -> int:
        return self.results.page_size

    @property
    def num_pages(self) -> int:
        return max(1, -(-self.total // self.page_size))

    @property
    def has_next(self) -> bool:
        return self.page < self.num_pages

    @property
    def has_previous(self) -> bool:
        return self.page > 1


def group_hits[I: "Index"](
    search: "Search[I]", by: "Field[Any]", *, hits_per_group: int = 3
) -> GroupedResults[I]:
    """The matches of ``search`` grouped by a field ``collapse()`` takes,
    at most ``hits_per_group`` shown of each. The search's ``page()``
    counts groups.
    """
    return run(_group_hits(search, by, hits_per_group))


async def agroup_hits[I: "Index"](
    search: "Search[I]", by: "Field[Any]", *, hits_per_group: int = 3
) -> GroupedResults[I]:
    return await arun(_group_hits(search, by, hits_per_group))


def diversify[I: "Index"](search: "Search[I]", by: "Field[Any]") -> Results[I]:
    """``search``'s results with the values of ``by``, a field
    ``collapse()`` takes, taking turns: the best hit of each value, then
    the second of each, and so on.

    Hits with the same value keep their order. Pinned hits keep their
    places, and so do the hits ranked before one with the same value, which
    could otherwise end up behind it. Both count as turns.
    """
    return run(_diversify(search, by))


async def adiversify[I: "Index"](search: "Search[I]", by: "Field[Any]") -> Results[I]:
    return await arun(_diversify(search, by))


@dataclass(frozen=True)
class _Ranking[I: "Index"]:
    search: "Search[I]"
    results: Results[I]
    """Every match in order, as the backend gave them; the spec has the
    page asked for."""
    field: str
    """The stored field grouped by."""

    def value(self, hit: Hit[I]) -> Any:
        return hit.doc._data.get(self.field)

    def group(self, hit: Hit[I]) -> tuple[str, Any]:
        value = self.value(hit)
        return ("id", hit.id) if value is None else ("value", value)

    def page(self) -> slice:
        start = (self.results.page - 1) * self.results.page_size
        return slice(start, start + self.results.page_size)

    def showing(self, hits: Iterable[Hit[I]]) -> Results[I]:
        """The search's results with just ``hits``, made ready to show."""
        # A cursor made from a sort key would continue the engine's order.
        shown = tuple(replace(hit, sort_key=None) for hit in hits)
        return self.search._annotate(
            replace(self.results, hits=shown), self.search.backend_alias
        )


def _group_hits[I: "Index"](
    search: "Search[I]", by: "Field[Any]", hits_per_group: int
) -> Steps[GroupedResults[I]]:
    if hits_per_group < 1:
        raise ValueError("hits_per_group must be at least 1.")
    ranking = yield from _rank(search, by)
    grouped: dict[tuple[str, Any], list[Hit[I]]] = {}
    for hit in ranking.results.hits:
        grouped.setdefault(ranking.group(hit), []).append(hit)
    members = list(grouped.values())[ranking.page()]
    results = ranking.showing(hit for hits in members for hit in hits[:hits_per_group])
    shown = iter(results.hits)
    groups = tuple(
        Group(
            value=ranking.value(hits[0]),
            hits=tuple(islice(shown, min(hits_per_group, len(hits)))),
            total=len(hits),
        )
        for hits in members
    )
    return GroupedResults(groups=groups, total=len(grouped), results=results)


def _diversify[I: "Index"](search: "Search[I]", by: "Field[Any]") -> Steps[Results[I]]:
    ranking = yield from _rank(search, by)
    hits = ranking.results.hits
    query = ranking.results.spec.query
    pins = {
        doc_id
        for node in (query.walk() if query is not None else ())
        if isinstance(node, Pinned)
        for doc_id in node.ids
    }
    order = _turns(
        [ranking.group(hit) for hit in hits],
        {position for position, hit in enumerate(hits) if hit.id in pins},
    )
    return ranking.showing(hits[position] for position in order[ranking.page()])


def _turns(groups: Sequence[Hashable], pinned: Collection[int]) -> list[int]:
    """The positions in ``groups``, each hit's group in ranked order, with
    the groups taking turns around the ``pinned`` positions.

    In an order by a field, pinned hits are anywhere. A group's hits up to
    its last pinned one stay where they are, and the others wait until that
    one has been placed: its order holds without moving a pin. There is
    always a hit to place, since the ranking itself meets those terms.
    """
    last_pin = {groups[position]: position for position in sorted(pinned)}
    first_seen: dict[Hashable, int] = {}
    had: Counter[Hashable] = Counter()
    waiting: defaultdict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for position, group in enumerate(groups):
        turn = had[group], first_seen.setdefault(group, len(first_seen)), position
        had[group] += 1
        if position > (last := last_pin.get(group, -1)):
            waiting[last].append(turn)
    ready = waiting[-1]
    heapify(ready)
    order = []
    for position, group in enumerate(groups):
        fixed = position <= last_pin.get(group, -1)
        order.append(position if fixed else heappop(ready)[-1])
        for turn in waiting.get(position, ()):
            heappush(ready, turn)
    return order


def _rank[I: "Index"](search: "Search[I]", by: "Field[Any]") -> Steps[_Ranking[I]]:
    backend = search.get_backend()
    index = search.stored_index()
    # As collapse() does: the same fields, read in the search's language.
    field = localize.localize(index, search.collapse(by).spec).collapse
    assert field is not None
    plan = picking.plan(search)
    main = plan.main if plan is not None else search
    spec = yield Call(main.rewritten, main.arewritten)
    _check(spec)
    counts: tuple[picking.Count, ...] = ()
    if plan is not None:
        counting = plan.counting
        counts = plan.counts((yield Call(counting.rewritten, counting.arewritten)))
    fields = spec.fields
    if fields is not None:
        fields = tuple(dict.fromkeys((*fields, field)))
    results = yield from _matches(backend, index, replace(spec, fields=fields))
    if counts:
        results = yield from picking.counted(backend, index, results, counts)
    asked = replace(
        results.spec, page=spec.page, page_size=spec.page_size, fields=spec.fields
    )
    return _Ranking(main, replace(results, spec=asked), field)


def _check(spec: "SearchSpec") -> None:
    if spec.after is not None or spec.snapshot is not None:
        raise InvalidSearch(
            "Grouped and diversified results page by number; use page() "
            "instead of after() and snapshot()."
        )
    if spec.collapse is not None:
        raise InvalidSearch(
            "A collapsed search has only the best hit of each group left; drop "
            "collapse() to group or diversify all of its hits."
        )


def _matches[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    """Every match of ``spec``, in order."""
    # Batches cached at different moments would disagree every time.
    for attempt in (spec, replace(spec, cache=False)):
        found = yield from _batches(backend, index, attempt)
        if found is not None:
            return found
    raise UnsupportedFeature(
        "grouping or diversifying incomplete or changing matches",
        backend=backend.alias,
        hint="The index was written to between two batches of matches, or the "
        "engine counts matches it doesn't return, as some do for vectors. "
        "Search again, or narrow the search.",
    )


def _batches[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I] | None]:
    """Every match, or ``None`` when the batches don't add up to the total."""
    limits = backend.features.limits
    limit = min(MAX_HITS, limits.max_total_hits or MAX_HITS)
    size = limits.page_size(min(limit, BATCH))
    # Spread the hits over whole batches with at most a few left over.
    size = limit // -(-limit // size)
    page = replace(spec, page=1, page_size=size)
    first = yield from _ranked_by_sift(backend, index, page, limit)
    if first is None:
        first = yield from _execute(backend, index, page)
    else:
        size = limit
    _require_all(backend, first, limit)
    if len(first.hits) != min(size, first.total):
        return None
    hits = list(first.hits)
    from_cache = first.from_cache
    # The query as the first batch ran it, so its text isn't embedded again.
    page = _uncounted(replace(first.spec, facets=spec.facets))
    while len(hits) < first.total:
        if len(hits) + size > limit:
            # A page ending beyond the engine's cap is refused, also when
            # the last hit is within it.
            size = math.gcd(len(hits), limit - len(hits))
        page = replace(page, page=len(hits) // size + 1, page_size=size)
        found = yield from _execute(backend, index, page)
        _require_all(backend, found, limit)
        if found.total != first.total or len(found.hits) != min(
            size, first.total - len(hits)
        ):
            return None
        hits.extend(found.hits)
        from_cache = from_cache and found.from_cache
    if len({hit.id for hit in hits}) != len(hits):
        return None
    return replace(first, hits=tuple(hits), from_cache=from_cache)


def _uncounted(spec: "SearchSpec") -> "SearchSpec":
    """``spec`` for the batches after the first, which counted its facets,
    finding the same hits."""
    if spec.native:
        # A hook may read or change the part of the request facets make.
        return spec
    if spec.query is not None and any(
        isinstance(node, Nearest | NearestText | Hybrid) for node in spec.query.walk()
    ):
        # Filters narrow the candidates the nearest are picked from, while
        # a facet's selection narrows the nearest themselves.
        chosen = tuple(f for f in spec.facets if selection_filters((f,)))
        return replace(spec, facets=chosen)
    return replace(
        spec, facets=(), filters=(*spec.filters, *selection_filters(spec.facets))
    )


def _execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    return (
        yield Call(
            lambda: backend.execute(index, spec), lambda: backend.aexecute(index, spec)
        )
    )


def _ranked_by_sift[I: "Index"](
    backend: "BaseBackend", index: type[I], page: "SearchSpec", limit: int
) -> Steps[Results[I] | None]:
    """The whole ranking at once where sift makes it itself, since it would
    rank every match again for each batch; ``None`` where the engine does."""
    whole = replace(page, page_size=limit)
    counting = minimum.needed(backend, page)
    if hybrid.find_hybrid(page) is not None and (
        counting or not backend.native_hybrid(index, page)
    ):
        backend.require(Feature.VECTOR_HYBRID)
        return (
            yield Call(
                lambda: hybrid.execute(backend, index, whole),
                lambda: hybrid.aexecute(backend, index, whole),
            )
        )
    if (
        not counting
        and relax.relaxing(page)
        and backend.features.support(Feature.TEXT_RELAX) is not Support.NATIVE
    ):
        return None
    if rerank.reranking(backend, page):
        return (
            yield Call(
                lambda: rerank.execute(backend, index, whole),
                lambda: rerank.aexecute(backend, index, whole),
            )
        )
    if counting:
        backend.validate(page, index)
        return (yield from minimum.search(backend, index, whole))
    return None


def _require_all(backend: "BaseBackend", found: Results[Any], limit: int) -> None:
    if found.total_is_exact and found.total <= limit:
        return
    hint = "Every match is needed. Narrow the search with filters."
    if limit < MAX_HITS:
        hint += f" The backend's max_total_hits ({limit}) also limits this."
    raise UnsupportedFeature(
        f"grouping or diversifying over {limit} matches or with an inexact total",
        backend=backend.alias,
        hint=hint,
    )
