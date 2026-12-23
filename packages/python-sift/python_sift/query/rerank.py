"""Ranking boosts on engines that can't multiply a score by a field's value
(Meilisearch, Typesense): sift ranks the matches itself.

A boost can lift any match onto any page, so the search runs without its
boosts for every match, in batches. Each hit's score is multiplied as
``python_sift.query.ranking`` says, and the page is cut from that order:
every page comes from the same one. Pinned hits stay first, and collapsing
waits for the boosts, which decide the best hit of a group.

A search with more matches than ``MAX_HITS`` or the engine's own cap, or
whose total the engine only estimates, raises ``UnsupportedFeature`` after
its first batch: an order over part of the matches would leave out hits
without a word.
"""

import datetime as dt
import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import minimum, ranking
from python_sift.query.facets import selection_filters
from python_sift.query.nodes import Everything, Hybrid, Nearest, NearestText, Pinned
from python_sift.results import Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_HITS = 10_000
"""Matches ranked at most. All of them are fetched for every page that
isn't cached, so this bounds what one search costs."""
BATCH = 1000
"""Hits asked for at a time, where the engine allows pages that large."""


def reranking(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    """Whether sift boosts this search itself: it has boosts, ranks by
    score, and the engine can't boost."""
    return (
        bool(spec.boosts)
        and not spec.sort
        and spec.after is None
        and backend.features.support(Feature.RANKING_BOOST) is not Support.NATIVE
    )


@dataclass(frozen=True)
class _Plan:
    batch: "SearchSpec"
    """The search without boosts, for its first batch."""
    limit: int
    """The matches the batches can reach."""


def _plan(backend: "BaseBackend", spec: "SearchSpec") -> _Plan:
    limits = backend.features.limits
    limit = min(MAX_HITS, limits.max_total_hits or MAX_HITS)
    size = min(limit, BATCH, limits.max_page_size or BATCH)
    if limits.max_total_hits is not None:
        # Spread the hits over whole batches with at most a few left over.
        size = limit // -(-limit // size)
    fields = spec.fields
    if fields is not None:
        # The boosted values and the groups are read from the hits.
        needed = [boost.field for boost in spec.boosts]
        if spec.collapse is not None:
            needed.append(spec.collapse)
        fields = tuple(dict.fromkeys((*fields, *needed)))
    batch = replace(
        spec, boosts=(), collapse=None, page=1, page_size=size, fields=fields
    )
    return _Plan(batch, limit)


def _refuse(backend: "BaseBackend", limit: int) -> UnsupportedFeature:
    hint = (
        "This engine can't boost, so sift has to rank every match. Narrow the "
        "search with filters, or drop boost() and sort by a field."
    )
    engine_limit = backend.features.limits.max_total_hits
    if engine_limit is not None and engine_limit < MAX_HITS:
        hint += f" The backend's max_total_hits ({engine_limit}) also limits this."
    return UnsupportedFeature(
        f"boosting over {limit} matches or with an inexact total",
        backend=backend.alias,
        hint=hint,
    )


def _by_nearness(spec: "SearchSpec") -> bool:
    """Whether vectors decide what matches. Engines then count candidates
    in the total that they don't return as hits."""
    return spec.query is not None and any(
        isinstance(node, Nearest | NearestText | Hybrid) for node in spec.query.walk()
    )


def _batches[I: "Index"](
    backend: "BaseBackend", index: type[I], plan: _Plan
) -> Steps[tuple[Results[I], list[Hit[I]]] | None]:
    """The first batch and every hit; ``None`` when a write between two
    batches left a hit out or repeated one."""
    page = plan.batch
    if minimum.needed(backend, page):
        # The word searches combine candidates before applying selections.
        # Do that once; their own engine requests already respect page sizes.
        backend.validate(page, index)
        combined = yield from minimum.search(
            backend, index, replace(page, page_size=plan.limit)
        )
        if not combined.total_is_exact or len(combined.hits) != combined.total:
            raise _refuse(backend, plan.limit)
        return combined, list(combined.hits)
    first: Results[I] = yield Call(
        lambda: backend.execute(index, page), lambda: backend.aexecute(index, page)
    )
    if not first.total_is_exact or first.total > plan.limit:
        raise _refuse(backend, plan.limit)
    nearness = _by_nearness(page)
    hits = list(first.hits)
    # The facets are counted once; what's selected in them still filters.
    page = replace(
        page, facets=(), filters=(*page.filters, *selection_filters(page.facets))
    )
    found = first
    while len(hits) < first.total and len(found.hits) == page.page_size:
        if len(hits) + page.page_size > plan.limit:
            # A request ending beyond the engine limit is refused even
            # when the actual last hit is within it.
            size = math.gcd(len(hits), plan.limit - len(hits))
            page = replace(page, page=len(hits) // size + 1, page_size=size)
        else:
            page = replace(page, page=page.page + 1)
        found = yield Call(
            lambda: backend.execute(index, page), lambda: backend.aexecute(index, page)
        )
        if not found.total_is_exact:
            raise _refuse(backend, plan.limit)
        if found.total != first.total:
            return None
        hits.extend(found.hits)
    if len({hit.id for hit in hits}) != len(hits):
        return None
    if len(hits) != first.total and not nearness:
        return None
    return first, hits


def _ranked[I: "Index"](spec: "SearchSpec", hits: list[Hit[I]]) -> list[Hit[I]]:
    """``hits`` in the boosted order, one per group when collapsing."""
    query = spec.query
    pins: dict[str, int] = {}
    if isinstance(query, Pinned):
        pins = {doc_id: place for place, doc_id in enumerate(dict.fromkeys(query.ids))}
        query = query.query
    # Without text every match is as relevant, whatever score engines give it.
    scored = query is not None and not isinstance(query, Everything)
    # One moment for all hits, so equal dates are lifted equally.
    now = dt.datetime.now(dt.UTC)

    def boosted(hit: Hit[I]) -> Hit[I]:
        if hit.id in pins:
            return replace(hit, score=None, sort_key=None)
        base = hit.score if scored and hit.score is not None else 1.0
        score = base * ranking.multiplier(spec.boosts, hit.doc._data, now)
        return replace(hit, score=score, sort_key=None)

    # Sorting is stable: equal scores keep the engine's order.
    ordered = sorted(
        map(boosted, hits),
        key=lambda hit: (pins.get(hit.id, len(pins)), -(hit.score or 0.0)),
    )
    if spec.collapse is None:
        return ordered
    best: dict[tuple[str, object], Hit[I]] = {}
    for hit in ordered:
        value = hit.doc._data.get(spec.collapse)
        # A document without a value is a group of its own.
        group = ("id", hit.id) if value is None else ("value", value)
        best.setdefault(group, hit)
    return list(best.values())


def _search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    if spec.collapse is not None:
        backend.require(Feature.RESULTS_COLLAPSE)
    plan = _plan(backend, spec)
    fetched = yield from _batches(backend, index, plan)
    if fetched is None:
        # Batches cached at different moments would disagree every time.
        fresh = replace(plan, batch=replace(plan.batch, cache=False))
        fetched = yield from _batches(backend, index, fresh)
    if fetched is None:
        raise UnsupportedFeature(
            "boosting while the matches change",
            backend=backend.alias,
            hint="The index was written to between two batches of matches. "
            "Search again, or narrow the search.",
        )
    first, hits = fetched
    ordered = _ranked(spec, hits)
    start = (spec.page - 1) * spec.page_size
    return Results(
        index=first.index,
        spec=spec,
        hits=tuple(ordered[start : start + spec.page_size]),
        total=len(ordered),
        facets=first.facets,
        raw=first.raw,
    )


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Results[I]:
    return run(_search(backend, index, spec))


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Results[I]:
    return await arun(_search(backend, index, spec))
