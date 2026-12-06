"""Selected ranges on range facets, the same on every backend.

A selection is a filter: hits and the other facets narrow to it. A
multi-select range facet's own counts must not narrow to its own
selection, or picking "under 50" would zero "50 to 100" and nobody could
pick both; those counts come from one more count-only search without it,
which keeps every other facet's selection as a filter. The extra search
runs only while a multi-select range is picked.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sift.query.facets import Bucket, FacetResult, RangeFacet, TermsFacet
from sift.query.nodes import AnyOf, Node
from sift.results import FacetResults

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.results import Results


def _selected(spec: "SearchSpec") -> list[RangeFacet]:
    return [f for f in spec.facets if isinstance(f, RangeFacet) and f.selected]


def _filters(
    spec: "SearchSpec", *, leaving_out: RangeFacet | None = None
) -> list[Node]:
    """Range selections as filters; for an own-counts search, also the
    terms selections (which a backend otherwise applies from the facets)."""
    found: list[Node] = []
    for facet in spec.facets:
        if facet is leaving_out:
            continue
        if isinstance(facet, RangeFacet) and facet.selected:
            selection = facet.selection()
            if selection is not None:
                found.append(selection)
        elif (
            leaving_out is not None and isinstance(facet, TermsFacet) and facet.selected
        ):
            found.append(AnyOf(facet.field, facet.selected))
    return found


def _narrowed(spec: "SearchSpec") -> "SearchSpec":
    return replace(spec, filters=(*spec.filters, *_filters(spec)))


def _own_counts(spec: "SearchSpec", facet: RangeFacet) -> "SearchSpec":
    return replace(
        spec,
        filters=(*spec.filters, *_filters(spec, leaving_out=facet)),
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


def execute(
    run: Callable[["SearchSpec"], "Results[Any]"], spec: "SearchSpec"
) -> "Results[Any]":
    if not _selected(spec):
        return run(spec)
    results = run(_narrowed(spec))
    own = {
        facet.field: run(_own_counts(spec, facet)).facets[facet.field]
        for facet in _selected(spec)
        if facet.multi
    }
    return _finish(spec, results, own)


async def aexecute(
    run: Callable[["SearchSpec"], Awaitable["Results[Any]"]], spec: "SearchSpec"
) -> "Results[Any]":
    if not _selected(spec):
        return await run(spec)
    multi = [facet for facet in _selected(spec) if facet.multi]
    results, *counted = await asyncio.gather(
        run(_narrowed(spec)), *(run(_own_counts(spec, facet)) for facet in multi)
    )
    own = {
        facet.field: found.facets[facet.field]
        for facet, found in zip(multi, counted, strict=True)
    }
    return _finish(spec, results, own)
