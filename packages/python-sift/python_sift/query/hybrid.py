"""Hybrid search by reciprocal rank fusion (RRF), on any backend.

A hybrid search runs its text query and its vector query as two searches
with the same filters, then ranks every document by
``(1 - ratio) / (K + text rank) + ratio / (K + vector rank)``
(``python_sift.query.fusion``). RRF only uses positions, so the engines'
incomparable score scales don't matter. Hybrid searches rank by relevance
and page by number: ``Search`` refuses ``order_by()`` and ``after()`` on
them.

Each side fetches enough hits to fill the requested page. Facets and
highlights come from the text side; ``total`` counts the text matches plus
vector hits the text didn't find.
"""

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import InvalidSearch
from python_sift.query import fusion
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


def split(spec: "SearchSpec") -> tuple["SearchSpec", "SearchSpec"]:
    found = find_hybrid(spec)
    assert found is not None
    hybrid, pins = found
    window = fusion.window(spec.page, spec.page_size)
    text_query = Pinned(pins, hybrid.text) if pins else hybrid.text
    text = replace(spec, query=text_query, page=1, page_size=window)
    vector = replace(
        spec,
        query=hybrid.vector,
        page=1,
        page_size=min(window, hybrid.vector.k),
        facets=(),
        highlight=(),
    )
    return text, vector


def fuse[I: "Index"](
    spec: "SearchSpec", text: "Results[I]", vector: "Results[I]"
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
    pinned = {doc_id: position for position, doc_id in enumerate(pins)}
    ordered = sorted(
        scores,
        key=lambda doc_id: (pinned.get(doc_id, len(pinned)), -scores[doc_id]),
    )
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
        total=text.total + extra,
        total_is_exact=text.total_is_exact and text.total <= len(text.hits),
        facets=text.facets,
        raw=raw,
    )


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    text, vector = split(spec)
    return fuse(spec, backend.execute(index, text), backend.execute(index, vector))


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    text, vector = split(spec)
    found = await asyncio.gather(
        backend.aexecute(index, text), backend.aexecute(index, vector)
    )
    return fuse(spec, *found)
