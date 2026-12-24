"""Keep hits above a score threshold before counting facets and paging."""

import math
from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.backends.memory import MemoryBackend, Row
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.grouping import _matches
from python_sift.query.facets import RangeFacet, TermsFacet
from python_sift.query.nodes import Pinned
from python_sift.query.sorting import by_score
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results

if TYPE_CHECKING:
    from python_sift.query.search import Search, SearchSpec
    from python_sift.schema.index import Index


def cutoff[I: "Index"](
    search: "Search[I]", *, minimum: float = 0, fraction: float = 0
) -> Results[I]:
    """Keep pins and hits scoring at least both ``minimum`` and ``fraction``
    of the best unpinned score. The search's page applies to the survivors."""
    return run(_cutoff(search, minimum, fraction))


async def acutoff[I: "Index"](
    search: "Search[I]", *, minimum: float = 0, fraction: float = 0
) -> Results[I]:
    return await arun(_cutoff(search, minimum, fraction))


def _keep[I: "Index"](
    found: Results[I], minimum: float, fraction: float, alias: str
) -> list[Hit[I]]:
    query = found.spec.query
    pins = set(query.ids) if isinstance(query, Pinned) else set()
    best = 0.0
    for hit in found:
        if hit.id in pins:
            continue
        if hit.score is None or not math.isfinite(hit.score):
            raise UnsupportedFeature(
                "a score cutoff without a finite score for every organic hit",
                backend=alias,
                hint="Use a scored query ordered by relevance.",
            )
        best = max(best, hit.score)
    threshold = max(minimum, fraction * best)
    return [
        hit
        for hit in found
        if hit.id in pins or (hit.score is not None and hit.score >= threshold)
    ]


def _cutoff[I: "Index"](
    search: "Search[I]", minimum: float, fraction: float
) -> Steps[Results[I]]:
    if isinstance(minimum, bool) or not math.isfinite(minimum) or minimum < 0:
        raise ValueError("minimum must be a finite non-negative score.")
    if isinstance(fraction, bool) or not 0 <= fraction <= 1:
        raise ValueError("fraction must be between 0 and 1.")
    spec: SearchSpec = yield Call(search.rewritten, search.arewritten)
    if not by_score(spec):
        raise InvalidSearch("A score cutoff needs a query or a boost.")
    if spec.after is not None or spec.snapshot is not None:
        raise InvalidSearch(
            "Use page() with a score cutoff, not after() or snapshot()."
        )
    if spec.collapse or spec.pick_within:
        raise InvalidSearch("A score cutoff needs ungrouped hits and facets.")
    backend = search.get_backend()
    index = search.stored_index()
    fields = spec.fields
    if fields is not None:
        fields = tuple(dict.fromkeys((*fields, *(f.field for f in spec.facets))))
    full = replace(spec, fields=fields)
    found = yield from _matches(backend, index, full)
    kept = _keep(found, minimum, fraction, backend.alias)
    cached = found.from_cache
    facets: dict[str, FacetResult] = {}
    rows: list[Row] = [(h.id, h.doc._data, h.score) for h in kept]
    for facet in spec.facets:
        source: list[Row] = rows
        if (
            isinstance(facet, TermsFacet | RangeFacet)
            and facet.multi
            and facet.selected
        ):
            # A disjunctive count needs its own ranking: the best match can
            # differ when the facet's selection is removed.
            others = tuple(
                replace(facet, selected=()) if other is facet else other
                for other in spec.facets
            )
            own = yield from _matches(backend, index, replace(full, facets=others))
            cached &= own.from_cache
            eligible = _keep(own, minimum, fraction, backend.alias)
            source = [(h.id, h.doc._data, h.score) for h in eligible]
        counted = MemoryBackend.count_facet(facet, source, {})
        if isinstance(facet, RangeFacet) and facet.selected:
            counted = replace(
                counted,
                buckets=tuple(
                    Bucket(b.value, b.count, b.value in facet.selected)
                    for b in counted.buckets
                ),
            )
        facets[facet.field] = counted
    start = (spec.page - 1) * spec.page_size
    page = tuple(
        replace(h, sort_key=None) for h in kept[start : start + spec.page_size]
    )
    return search._annotate(
        Results(
            index=index,
            spec=spec,
            hits=page,
            total=len(kept),
            facets=FacetResults(facets),
            from_cache=cached,
        ),
        backend.alias,
    )
