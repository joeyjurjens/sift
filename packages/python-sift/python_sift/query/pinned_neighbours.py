"""Pins on top of the nearest vectors, on engines that can't pin those, or
can't count them.

Meilisearch only ranks by a vector or by text, and its pins are merged into
a text ranking. Typesense pins neighbours itself, but counts a pin that is
also a neighbour twice in the total, and leaves the pins out of numeric
facets and facet value lookups. Here the pinned documents that pass the
filters and the ``k`` nearest are two searches, and every page is cut from
the same merged list. A pin that is also a neighbour takes one place and
brings no neighbour ``k + 1`` along, as on engines that pin themselves.

The merged list is complete, so facets are counted from its documents. A
multi-select facet with a selection needs a list of its own: without that
selection, other documents are pinned and nearest.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from itertools import batched
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.facet_values import count_values
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import hybrid
from python_sift.query.facets import Facet, RangeFacet, TermsFacet, selection_filters
from python_sift.query.minimum import _merged
from python_sift.query.nodes import DocumentIds, Nearest, NearestText, Pinned
from python_sift.query.range_selection import marked
from python_sift.results import Bucket, FacetResult, FacetResults, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def needed(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    return (
        backend.family in {"meilisearch", "typesense"}
        and isinstance(spec.query, Pinned)
        and isinstance(spec.query.query, Nearest | NearestText)
    )


def check(backend: "BaseBackend", spec: "SearchSpec") -> None:
    """Refuse what the merged list can't honour, before anything is sent."""
    if spec.native:
        # A hook edits the vector query. Pins are looked up without a vector,
        # so what the hook leaves out could come back as a pin.
        raise UnsupportedFeature(
            "native() hooks on nearest-vector results with pins",
            backend=backend.alias,
            hint="Use filter() to narrow the search, or drop the pins.",
        )
    assert isinstance(spec.query, Pinned)
    _, limit = hybrid.window(backend)
    if len(spec.query.ids) > limit:
        raise UnsupportedFeature(
            f"pinning more than {limit} documents on nearest-vector results",
            backend=backend.alias,
            hint="Pin fewer documents.",
        )


def _require_all(
    backend: "BaseBackend", asked: tuple[str, ...], found: Results[Any]
) -> None:
    """The engine's live limit can be lower than the configured one, which
    would leave out pins as if they didn't pass the filters."""
    ids = {hit.id for hit in found}
    if (
        found.total_is_exact
        and len(ids) == len(found) == found.total
        and ids.issubset(asked)
    ):
        return
    raise UnsupportedFeature(
        "pinning with an incomplete lookup of the pinned documents",
        backend=backend.alias,
        hint="Pin fewer documents, or raise the engine's result limit and run "
        "sift setup.",
    )


def _reading(
    index: type["Index"], spec: "SearchSpec", names: Iterable[str]
) -> "SearchSpec":
    from python_sift.query.search import stored_names

    if spec.fields is None:
        return spec
    fields = dict.fromkeys((*spec.fields, *stored_names(index, tuple(names))))
    return replace(spec, fields=tuple(fields))


def _ranking[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    spec: "SearchSpec",
    leaving_out: str | None = None,
) -> Steps[Results[I]]:
    """The pins and then the other neighbours, within the facets' selections."""
    query = spec.query
    assert isinstance(query, Pinned)
    assert isinstance(query.query, Nearest | NearestText)
    batch, limit = hybrid.window(backend)
    k = query.query.k
    plain = replace(
        spec,
        filters=(
            *spec.filters,
            *selection_filters(spec.facets, leaving_out=leaving_out),
        ),
        facets=(),
        collapse=None,
        page=1,
    )
    vector = replace(plain, query=query.query, page_size=min(batch, k))
    # A total that reaches the engine's limit may be a larger one, cut off.
    chunks = list(batched(query.ids, max(1, min(batch, limit - 1))))
    lookups = [
        replace(
            plain,
            query=None,
            filters=(*plain.filters, DocumentIds(chunk)),
            sort=(),
            boosts=(),
            highlight=(),
            page_size=len(chunk),
        )
        for chunk in chunks
    ]
    searches = [vector, *lookups]

    async def together() -> list[Results[I]]:
        return await asyncio.gather(*(backend.aexecute(index, s) for s in searches))

    near, *found = yield Call(
        lambda: [backend.execute(index, s) for s in searches], together
    )
    for chunk, results in zip(chunks, found, strict=True):
        _require_all(backend, chunk, results)
    near = yield from hybrid.collect(backend, index, vector, near, k, limit)
    if len(near.hits) < min(k, near.total):
        # The total and the facet counts are taken from these hits.
        raise UnsupportedFeature(
            "pinning on fewer nearest vectors than the engine counted",
            backend=backend.alias,
            hint="Search again, narrow the search with filters or drop the pins.",
        )
    pins = set(query.ids)
    pinned = {hit.id: hit for results in found for hit in results}
    for hit in near:
        # The lookup can miss a pin written just after it.
        if hit.id in pins:
            pinned.setdefault(hit.id, replace(hit, score=None))
    hits = (
        *(pinned[doc_id] for doc_id in query.ids if doc_id in pinned),
        *(hit for hit in near if hit.id not in pinned),
    )
    return replace(near, hits=hits, total=len(hits))


def _counted(backend: "BaseBackend", facet: Facet, found: Results[Any]) -> FacetResult:
    from python_sift.backends.memory import MemoryBackend

    if isinstance(facet, TermsFacet):
        values = count_values(backend, found, facet.field, "")
        return _merged(backend, facet, [FacetResult(facet.field, tuple(values))])
    rows = [(hit.id, hit.doc._data, hit.score) for hit in found]
    return marked(facet, MemoryBackend.count_facet(facet, rows, {}))


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    apart = [
        facet
        for facet in spec.facets
        if isinstance(facet, TermsFacet | RangeFacet) and facet.multi and facet.selected
    ]
    shared = [facet for facet in spec.facets if facet not in apart]
    read = [facet.field for facet in shared]
    if spec.collapse is not None:
        read.append(spec.collapse)
    rankings = [
        _ranking(backend, index, _reading(index, spec, read)),
        *(
            _ranking(
                backend,
                index,
                _reading(index, replace(spec, fields=(), highlight=()), (facet.field,)),
                facet.field,
            )
            for facet in apart
        ),
    ]

    async def together() -> list[Results[I]]:
        return await asyncio.gather(*map(arun, rankings))

    main, *own = yield Call(lambda: [run(ranking) for ranking in rankings], together)
    source = {facet.field: found for facet, found in zip(apart, own, strict=True)}
    hits = main.hits
    if spec.collapse is not None:
        hits = tuple(hybrid.collapsed(backend, hits, spec.collapse))
    start = (spec.page - 1) * spec.page_size
    return replace(
        main,
        spec=spec,
        hits=hits[start : start + spec.page_size],
        total=len(hits),
        facets=FacetResults(
            {
                facet.field: _counted(backend, facet, source.get(facet.field, main))
                for facet in spec.facets
            }
        ),
    )


def facet_values(
    backend: "BaseBackend",
    index: type["Index"],
    narrowed: "SearchSpec",
    field: str,
    prefix: str,
    size: int,
) -> list[Bucket]:
    """``narrowed`` has the selections of the other facets as filters."""
    reading = _reading(index, replace(narrowed, fields=()), (field,))
    found = run(_ranking(backend, index, reading))
    return count_values(backend, found, field, prefix)[:size]
