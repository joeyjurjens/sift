"""Facet selections that must narrow a search before the engine runs it.

A selection is a filter: hits and the other facets narrow to it. A
multi-select facet's own counts must not narrow to its own selection, or
picking "under 50" would zero "50 to 100" and nobody could pick both;
those counts come from a search of their own without it, which keeps every
other facet's selection as a filter.

That goes for selected ranges on every engine. Selected values are left to
the engine, which narrows the matches to them, except in a vector search.
There the ``k`` nearest must be picked among the documents that pass the
selections: narrowing afterwards finds nothing when the nearest of the
chosen kind comes in at ``k + 1``. Each count is then a ranking of its own,
since other documents are the nearest without the selection.

The extra searches run only while a multi-select facet has a selection,
over the same snapshot as the hits when the search has one.
"""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.facets import Facet, RangeFacet, TermsFacet, selection_filters
from python_sift.query.minimum import _merged
from python_sift.query.rerank import _by_nearness
from python_sift.results import Bucket, FacetResult, FacetResults

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

type Selectable = TermsFacet | RangeFacet

MAX_VALUES = 10_000
"""Facet values read at most to find the count of a rare selected one."""
_FILTERS_EACH_COUNT = frozenset({"meilisearch", "typesense"})
"""Engines whose backends already send every facet with a selection its own
vector query, filtered by the other selections."""


def _selected(backend: "BaseBackend", spec: "SearchSpec") -> list[Selectable]:
    """The facets whose selections are applied here, not by the backend."""
    kinds = (
        (RangeFacet, TermsFacet)
        if _by_nearness(spec) and backend.family not in _FILTERS_EACH_COUNT
        else (RangeFacet,)
    )
    return [f for f in spec.facets if isinstance(f, kinds) and f.selected]


def _narrowed(spec: "SearchSpec", selected: list[Selectable]) -> "SearchSpec":
    # The other selections stay with their facets: the backend applies those.
    filters = (*spec.filters, *selection_filters(selected))
    if spec.native:
        # A hook may read or change the part of the request facets make.
        return replace(spec, filters=filters)
    apart = [f for f in selected if isinstance(f, TermsFacet) and f.multi]
    return replace(
        spec, filters=filters, facets=tuple(f for f in spec.facets if f not in apart)
    )


def _own_counts(spec: "SearchSpec", facet: Selectable) -> "SearchSpec":
    return replace(
        spec,
        filters=(
            *spec.filters,
            *selection_filters(spec.facets, leaving_out=facet.field),
        ),
        facets=(replace(facet, selected=()),),
        highlight=(),
        snippets=None,
        sort=(),
        collapse=None,
        page=1,
        page_size=1,
        after=None,
        after_sort="",
        snapshot=None,
    )


def _count(
    backend: "BaseBackend",
    spec: "SearchSpec",
    facet: Selectable,
    ask: Callable[["SearchSpec"], Steps["Results[Any]"]],
) -> Steps[FacetResult]:
    """``facet`` counted without its own selection, which is marked."""
    counting = _own_counts(spec, facet)
    if isinstance(facet, RangeFacet):
        found = yield from ask(counting)
        return marked(facet, found.facets[facet.field])
    chosen = {backend.bucket_identity(value) for value in facet.selected}
    size = facet.size
    while True:
        # Filtering by a selected value that is too rare for the list would
        # change which documents are the nearest. Ask for a longer list.
        page = replace(counting, facets=(replace(facet, size=size, selected=()),))
        found = yield from ask(page)
        counted = found.facets[facet.field]
        listed = {backend.bucket_identity(bucket.value) for bucket in counted.buckets}
        if chosen <= listed or len(counted.buckets) < size:
            return _merged(backend, facet, [counted])
        if size >= MAX_VALUES:
            raise UnsupportedFeature(
                f"selected values outside the first {size} facet values",
                backend=backend.alias,
                hint="Narrow the search with filters or reduce the number of "
                "neighbours.",
            )
        size = min(MAX_VALUES, max(100, 10 * size))


def marked(facet: Facet, counted: FacetResult) -> FacetResult:
    """``counted`` with ``facet``'s selected ranges marked."""
    if not isinstance(facet, RangeFacet) or not facet.selected:
        return counted
    return replace(
        counted,
        buckets=tuple(
            Bucket(bucket.value, bucket.count, bucket.value in facet.selected)
            for bucket in counted.buckets
        ),
    )


def _finish(
    spec: "SearchSpec", results: "Results[Any]", own: dict[str, FacetResult]
) -> "Results[Any]":
    facets = {
        facet.field: own[facet.field]
        if facet.field in own
        else marked(facet, results.facets[facet.field])
        for facet in spec.facets
        if facet.field in own or facet.field in results.facets
    }
    # The original spec, but with the snapshot id the hits came from.
    kept = replace(spec, snapshot=results.spec.snapshot)
    return replace(results, spec=kept, facets=FacetResults(facets))


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    def ask(one: "SearchSpec") -> Steps["Results[I]"]:
        return (
            yield Call(
                lambda: backend._execute(index, one),
                lambda: backend._aexecute(index, one),
            )
        )

    selected = _selected(backend, spec)
    if not selected:
        return (yield from ask(spec))
    multi = [facet for facet in selected if facet.multi]
    narrowed = _narrowed(spec, selected)
    if spec.snapshot is not None:
        return (yield from _over_snapshot(backend, spec, narrowed, multi, ask))

    async def together() -> "tuple[Results[I], list[FacetResult]]":
        return await asyncio.gather(
            arun(ask(narrowed)),
            asyncio.gather(*(arun(_count(backend, spec, f, ask)) for f in multi)),
        )

    results, counted = yield Call(
        lambda: (
            run(ask(narrowed)),
            [run(_count(backend, spec, facet, ask)) for facet in multi],
        ),
        together,
    )
    return _finish(spec, results, {found.field: found for found in counted})


def _over_snapshot[I: "Index"](
    backend: "BaseBackend",
    spec: "SearchSpec",
    narrowed: "SearchSpec",
    multi: list[Selectable],
    ask: Callable[["SearchSpec"], Steps["Results[I]"]],
) -> Steps["Results[I]"]:
    """One search after the other: a snapshot's id can change with every
    request, and the next one must use the latest."""
    assert spec.snapshot is not None
    opened = spec.snapshot.id is None
    results = yield from ask(narrowed)
    snapshot = results.spec.snapshot

    def follow(one: "SearchSpec") -> Steps["Results[I]"]:
        nonlocal snapshot
        found = yield from ask(replace(one, snapshot=snapshot))
        snapshot = found.spec.snapshot
        return found

    try:
        own = {}
        for facet in multi:
            own[facet.field] = yield from _count(backend, spec, facet, follow)
        latest = replace(results, spec=replace(results.spec, snapshot=snapshot))
        return _finish(spec, latest, own)
    except GeneratorExit:
        # An abandoned coroutine can't wait on anything any more; the
        # snapshot expires after keep_alive.
        raise
    except BaseException as error:
        # No cursor reaches the caller to close a snapshot opened here. One
        # from the caller's cursor stays open for a retry.
        if opened and snapshot is not None:
            yield from backend.release_snapshot(snapshot, error)
        raise
