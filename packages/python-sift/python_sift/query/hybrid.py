"""Hybrid search by reciprocal rank fusion (RRF), on any backend.

A hybrid search runs its text query and its vector query as two searches
with the same filters, then ranks every document by
``(1 - ratio) / (K + text rank) + ratio / (K + vector rank)``
(``python_sift.query.fusion``). RRF only uses positions, so the engines'
incomparable score scales don't matter. Hybrid searches rank by relevance
and page by number: ``Search`` refuses ``order_by()`` and ``after()`` on
them.

Every vector hit can move up when its text rank becomes known. Read text
until all those ranks are known and the page can be filled. Facets and
highlights come from the text side; ``total`` counts the text matches plus
vector hits the text didn't find.
"""

import asyncio
import math
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.query import fusion
from python_sift.query.facets import selection_filters
from python_sift.query.nodes import Hybrid, Pinned
from python_sift.results import Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def find_hybrid(spec: "SearchSpec") -> tuple[Hybrid, tuple[str, ...]] | None:
    """The spec's hybrid query and any ids pinned on top of it."""
    query = spec.query
    if isinstance(query, Pinned) and isinstance(query.query, Hybrid):
        return query.query, query.ids
    if isinstance(query, Hybrid):
        return query, ()
    return None


def single_side(spec: "SearchSpec") -> "SearchSpec":
    """Zero weight excludes a ranking's candidates as well as its scores."""
    found = find_hybrid(spec)
    if found is None:
        return spec
    query, pins = found
    if query.semantic_ratio not in (0, 1):
        return spec
    side = query.vector if query.semantic_ratio else query.text
    return replace(spec, query=Pinned(pins, side) if pins else side)


def check_hybrid(spec: "SearchSpec") -> None:
    """Refuse what a hybrid search can't do, where the search is built
    rather than when it runs."""
    if find_hybrid(spec) is None:
        return
    if spec.sort:
        raise InvalidSearch(
            "Hybrid searches rank by relevance; drop order_by(), or search "
            "text or vectors alone to sort."
        )
    if spec.after is not None:
        raise InvalidSearch(
            "Hybrid searches page by number, not by cursor; use page() "
            "instead of after()."
        )


MAX_HITS = 10_000


def split(spec: "SearchSpec", batch: int) -> tuple["SearchSpec", "SearchSpec"]:
    found = find_hybrid(spec)
    assert found is not None
    hybrid, pins = found
    if spec.collapse is not None:
        fields = spec.fields
        if fields is not None and spec.collapse not in fields:
            fields = (*fields, spec.collapse)
        spec = replace(spec, collapse=None, fields=fields)
    text_query = Pinned(pins, hybrid.text) if pins else hybrid.text
    text = replace(spec, query=text_query, page=1, page_size=batch)
    vector = replace(
        spec,
        query=hybrid.vector,
        page=1,
        page_size=min(batch, hybrid.vector.k),
        filters=(*spec.filters, *selection_filters(spec.facets)),
        facets=(),
        highlight=(),
    )
    return text, vector


def collapsed[I: "Index"](
    backend: "BaseBackend", hits: Iterable[Hit[I]], field: str
) -> list[Hit[I]]:
    """The first hit of each value of ``field``; without one, a hit is its
    own group."""
    groups: dict[tuple[Any, str | None], Hit[I]] = {}
    for hit in hits:
        value = backend.bucket_identity(hit.doc._data.get(field))
        groups.setdefault((value, hit.id if value is None else None), hit)
    return list(groups.values())


def fuse[I: "Index"](
    backend: "BaseBackend", spec: "SearchSpec", text: "Results[I]", vector: "Results[I]"
) -> "Results[I]":
    found = find_hybrid(spec)
    assert found is not None
    hybrid, pins = found
    ratio = hybrid.semantic_ratio
    scores: dict[str, float] = {}
    hits: dict[str, Hit[I]] = {}
    for hit, score in fusion.ranked(text.hits, 1 - ratio):
        scores[hit.id] = score
        hits[hit.id] = hit
    for hit, score in fusion.ranked(vector.hits, ratio):
        scores[hit.id] = scores.get(hit.id, 0.0) + score
        hits.setdefault(hit.id, hit)
    pinned = {doc_id: position for position, doc_id in enumerate(dict.fromkeys(pins))}
    ordered = sorted(
        scores,
        key=lambda doc_id: (pinned.get(doc_id, len(pinned)), -scores[doc_id]),
    )
    if spec.collapse is not None:
        leaders = collapsed(backend, (hits[key] for key in ordered), spec.collapse)
        ordered = [hit.id for hit in leaders]
    start = (spec.page - 1) * spec.page_size
    page = tuple(
        replace(hits[doc_id], score=scores[doc_id], sort_key=None)
        for doc_id in ordered[start : start + spec.page_size]
    )
    text_ids = {hit.id for hit in text.hits}
    extra = sum(1 for hit in vector.hits if hit.id not in text_ids)
    raw: Any = {"text": text.raw, "vector": vector.raw}
    return Results(
        index=text.index,
        spec=spec,
        hits=page,
        total=len(ordered) if spec.collapse is not None else text.total + extra,
        total_is_exact=text.total_is_exact and vector.total_is_exact,
        facets=text.facets,
        raw=raw,
    )


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return run(_search(backend, index, spec))


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return await arun(_search(backend, index, spec))


def window(backend: "BaseBackend") -> tuple[int, int]:
    """The page size a whole ranking is read in, and the hits it can reach."""
    limits = backend.features.limits
    limit = min(MAX_HITS, limits.max_total_hits or MAX_HITS)
    batch = limits.page_size(min(250, limit))
    return limit // -(-limit // batch), limit


def _search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    batch, limit = window(backend)
    text, vector = split(spec, batch)
    hybrid = find_hybrid(spec)
    assert hybrid is not None
    k = hybrid[0].vector.k

    async def both() -> tuple[Results[I], Results[I]]:
        return await asyncio.gather(
            backend.aexecute(index, text), backend.aexecute(index, vector)
        )

    words, near = yield Call(
        lambda: (backend.execute(index, text), backend.execute(index, vector)), both
    )
    near = yield from collect(backend, index, vector, near, k, limit)
    words = yield from collect(
        backend,
        index,
        text,
        words,
        limit + 1 if spec.collapse is not None else spec.page * spec.page_size,
        limit,
        overlap={hit.id for hit in near.hits},
    )
    return fuse(backend, spec, words, near)


def collect[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    page: "SearchSpec",
    first: Results[I],
    depth: int,
    limit: int,
    *,
    overlap: set[str] | None = None,
) -> Steps[Results[I]]:
    """``first``, the first page of a ranking, with the hits of the pages
    after it: ``depth`` of them, or as many as it takes to find ``overlap``."""
    hits: list[Hit[I]] = []
    seen: set[str] = set()
    found = first
    while True:
        hits.extend(found.hits)
        seen.update(hit.id for hit in found)
        if (
            not found.total_is_exact
            or found.total != first.total
            or len(seen) != len(hits)
        ):
            break
        if len(hits) == first.total or (
            len(hits) >= depth and (overlap is None or overlap <= seen)
        ):
            return replace(first, hits=tuple(hits[:depth] if overlap is None else hits))
        if len(found.hits) < page.page_size:
            # Some engines count all eligible vectors but return only the
            # nearest neighbours, which can be fewer than k.
            if overlap is None:
                return replace(first, hits=tuple(hits))
            break
        if len(hits) >= limit:
            break
        if len(hits) + page.page_size > limit:
            page = replace(page, page_size=math.gcd(len(hits), limit - len(hits)))
        page = replace(page, page=len(hits) // page.page_size + 1)
        found = yield Call(
            lambda: backend.execute(index, page),
            lambda: backend.aexecute(index, page),
        )
    raise UnsupportedFeature(
        f"vector or hybrid ranking with incomplete or changing candidates, or requiring more than {limit} hits per side",
        backend=backend.alias,
        hint="Narrow the search with filters or reduce the number of neighbours.",
    )
