"""Selected ranges on range facets, the same on every backend.

A selection is a filter: hits and the other facets narrow to it. A
multi-select range facet's own counts must not narrow to its own
selection, or picking "under 50" would zero "50 to 100" and nobody could
pick both; those counts come from one more count-only search without it,
which keeps every other facet's selection as a filter. The extra search
runs only while a multi-select range is picked, over the same snapshot as
the hits when the search has one.
"""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Call, Steps
from python_sift.query.facets import RangeFacet, selection_filters
from python_sift.results import Bucket, FacetResult, FacetResults

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.cursor import Snapshot
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index


def _selected(spec: "SearchSpec") -> list[RangeFacet]:
    return [f for f in spec.facets if isinstance(f, RangeFacet) and f.selected]


def _narrowed(spec: "SearchSpec") -> "SearchSpec":
    # Terms selections stay with their facets: the backend applies those.
    return replace(spec, filters=(*spec.filters, *selection_filters(_selected(spec))))


def _own_counts(spec: "SearchSpec", facet: RangeFacet) -> "SearchSpec":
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


def _finish(
    spec: "SearchSpec", results: "Results[Any]", own: dict[str, FacetResult]
) -> "Results[Any]":
    facets = dict(results.facets)
    for facet in _selected(spec):
        counted = own.get(facet.field, facets.get(facet.field))
        if counted is None:
            continue
        chosen = set(facet.selected)
        facets[facet.field] = replace(
            counted,
            buckets=tuple(
                Bucket(bucket.value, bucket.count, bucket.value in chosen)
                for bucket in counted.buckets
            ),
        )
    # The original spec, but with the snapshot id the hits came from.
    kept = replace(spec, snapshot=results.spec.snapshot)
    return replace(results, spec=kept, facets=FacetResults(facets))


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    def ask(one: "SearchSpec") -> "Call[Results[I]]":
        return Call(
            lambda: backend._execute(index, one), lambda: backend._aexecute(index, one)
        )

    if not _selected(spec):
        return (yield ask(spec))
    multi = [facet for facet in _selected(spec) if facet.multi]
    if spec.snapshot is not None:
        return (yield from _over_snapshot(backend, spec, multi, ask))
    asked = [ask(_narrowed(spec)), *(ask(_own_counts(spec, facet)) for facet in multi)]

    async def together() -> "list[Results[I]]":
        return await asyncio.gather(*(one.arun() for one in asked))

    results, *counted = yield Call(lambda: [one.run() for one in asked], together)
    own = {
        facet.field: found.facets[facet.field]
        for facet, found in zip(multi, counted, strict=True)
    }
    return _finish(spec, results, own)


def _over_snapshot[I: "Index"](
    backend: "BaseBackend",
    spec: "SearchSpec",
    multi: list[RangeFacet],
    ask: Callable[["SearchSpec"], "Call[Results[I]]"],
) -> Steps["Results[I]"]:
    """One search after the other: a snapshot's id can change with every
    request, and the next one must use the latest."""
    assert spec.snapshot is not None
    opened = spec.snapshot.id is None
    results = yield ask(_narrowed(spec))
    snapshot = results.spec.snapshot
    try:
        own = {}
        for facet in multi:
            counts = replace(_own_counts(spec, facet), snapshot=snapshot)
            found = yield ask(counts)
            snapshot = found.spec.snapshot
            own[facet.field] = found.facets[facet.field]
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
            try:
                yield _closing(backend, snapshot)
            except Exception as failure:  # noqa: BLE001 - the search's error matters
                error.add_note(f"Closing its snapshot failed too: {failure!r}")
        raise


def _closing(backend: "BaseBackend", snapshot: "Snapshot") -> Call[None]:
    def close() -> None:
        backend.close_snapshot(snapshot)

    # Shielded, so cancelling the search once more doesn't stop the close.
    return Call(close, lambda: asyncio.shield(backend.run_blocking(close)))
