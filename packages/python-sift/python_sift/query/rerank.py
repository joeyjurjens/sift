"""Ranking boosts on engines that can't multiply a score by a field's value
(Meilisearch, Typesense): sift re-ranks the top of the results itself.

The search runs without its boosts for the first ``WINDOW`` hits (or as
many as fill the page asked for, up to the engine's own cap), each hit's
score is multiplied as ``python_sift.query.ranking`` says, and the page is
cut from that order. Pinned hits stay first. The total and facets are the
engine's, as boosts don't change what matches.

A hit further down than the window can't be lifted into it: with many
matches, a strongly boosted one may rank lower than on engines that boost
natively.
"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.query import ranking
from python_sift.results import Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

WINDOW = 200
"""Hits re-ranked at least, so a boost can lift one from below the page."""
MAX_WINDOW = 1000


def reranking(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    """Whether sift boosts this search itself: it has boosts, ranks by
    score, and the engine can't boost."""
    return (
        bool(spec.boosts)
        and not spec.sort
        and spec.after is None
        and backend.features.support(Feature.RANKING_BOOST) is not Support.NATIVE
    )


def _plan(backend: "BaseBackend", spec: "SearchSpec") -> tuple["SearchSpec", int, int]:
    """The search to run page by page, its page size, and the window."""
    limits = backend.features.limits
    window = min(MAX_WINDOW, max(WINDOW, spec.page * spec.page_size))
    if limits.max_total_hits is not None:
        window = min(window, limits.max_total_hits)
    step = min(window, limits.max_page_size or window)
    fields = spec.fields
    if fields is not None:
        # The boosted values are read from the hits.
        fields = tuple(dict.fromkeys((*fields, *(b.field for b in spec.boosts))))
    plain = replace(spec, boosts=(), page=1, page_size=step, fields=fields)
    return plain, step, window


def _ranked[I: "Index"](
    spec: "SearchSpec", first: Results[I], hits: list[Hit[I]]
) -> Results[I]:
    pinned = [hit for hit in hits if spec.query is not None and hit.score is None]
    scored = []
    for position, hit in enumerate(hits):
        if spec.query is not None and hit.score is None:
            continue
        base = hit.score if hit.score is not None else 1.0
        score = base * ranking.multiplier(spec.boosts, hit.doc._data)
        scored.append((-score, position, replace(hit, score=score, sort_key=None)))
    ordered = [*pinned, *(hit for _, _, hit in sorted(scored))]
    start = (spec.page - 1) * spec.page_size
    raw: Any = first.raw
    return Results(
        index=first.index,
        spec=spec,
        hits=tuple(ordered[start : start + spec.page_size]),
        total=first.total,
        total_is_exact=first.total_is_exact,
        facets=first.facets,
        raw=raw,
    )


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Results[I]:
    plain, step, window = _plan(backend, spec)
    first = backend.execute(index, plain)
    hits = list(first.hits)
    page = 1
    while len(hits) < min(window, first.total) and len(first.hits) == step:
        page += 1
        more = backend.execute(index, replace(plain, page=page, facets=()))
        if not more.hits:
            break
        hits.extend(more.hits)
    return _ranked(spec, first, hits[:window])


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Results[I]:
    plain, step, window = _plan(backend, spec)
    first = await backend.aexecute(index, plain)
    hits = list(first.hits)
    page = 1
    while len(hits) < min(window, first.total) and len(first.hits) == step:
        page += 1
        more = await backend.aexecute(index, replace(plain, page=page, facets=()))
        if not more.hits:
            break
        hits.extend(more.hits)
    return _ranked(spec, first, hits[:window])
