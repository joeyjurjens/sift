"""Facets that pick within one element of a nested field: a red M variant,
not a red S next to a blue M.

    search = (
        ProductIndex.search("shirt")
        .pick_within(ProductIndex.variants)
        .facet(
            ProductIndex.variants.color.terms(multi=True).select("red"),
            ProductIndex.variants.size.terms(multi=True).select("M"),
        )
    )

Without ``pick_within``, each facet's selection is a filter of its own,
and a shirt with a red S and a blue M is found for "red" and "M". With
it, the selections on the field's facets hold for one element together:

- **Hits:** the selections become one ``match()`` filter, so hits are
  right on every engine that filters within an element
  (``Feature.FILTER_NESTED``), and ``hit.matched`` names the elements.
- **Counts:** within one element too. Each facet of the group is counted
  from the elements of the products the other facets' selections leave
  (its own left out, so values stay pickable together, red *and* blue):
  with "M" ticked, the colour facet counts products with an M variant of
  that colour. The elements come with the documents, so sift counts them
  itself, alike on every engine. Each facet in a group with a selection
  costs one search, in pages of up to ``FACET_SCAN`` products. If the
  engine can't return all of them, sift refuses to report partial counts.
"""

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from heapq import nsmallest
from math import gcd
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import cursor, facets
from python_sift.query.evaluate import element_test
from python_sift.query.facets import FACET_SCAN, TermsFacet
from python_sift.query.nodes import And, AnyOf, Node, Within
from python_sift.query.sorting import by_score
from python_sift.results import Bucket, FacetResult, FacetResults

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import Search, SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index


def facets_per_nested(index: type["Index"], faceted: Iterable[str]) -> dict[str, int]:
    """How many of the ``faceted`` fields are sub-fields of each nested
    field of ``index``: two or more is where picking within one matters."""
    nested = {name for name, composite in index._objects.items() if composite.nested}
    counts: dict[str, int] = {}
    for field in faceted:
        path, dot, _sub = field.partition(".")
        if dot and path in nested:
            counts[path] = counts.get(path, 0) + 1
    return counts


def _grouped(spec: "SearchSpec") -> dict[str, list[TermsFacet]]:
    """The facets each picked field groups, when one has a selection."""
    found: dict[str, list[TermsFacet]] = {}
    for path in spec.pick_within:
        group = [
            facet
            for facet in spec.facets
            if isinstance(facet, TermsFacet) and facet.field.startswith(f"{path}.")
        ]
        if any(facet.selected for facet in group):
            found[path] = group
    return found


def _within(path: str, group: Sequence[TermsFacet]) -> Node | None:
    """One element holding every selection of ``group``."""
    parts: list[Node] = [
        AnyOf(facet.field, tuple(facet.selected)) for facet in group if facet.selected
    ]
    if not parts:
        return None
    return Within(path, parts[0] if len(parts) == 1 else And(tuple(parts)))


def selection_filters(
    spec: "SearchSpec", *, leaving_out: TermsFacet | None = None
) -> tuple[Node, ...]:
    """Every facet selection of ``spec`` as filters, but ``leaving_out``'s:
    a picked field's as one element holding them all, the others each on
    their own. What a search without the facets filters by."""
    grouped = _grouped(spec)
    in_groups = {id(facet) for group in grouped.values() for facet in group}
    found = [
        node
        for path, group in grouped.items()
        if (node := _within(path, [f for f in group if f is not leaving_out]))
        is not None
    ]
    found += facets.selection_filters(f for f in spec.facets if id(f) not in in_groups)
    return tuple(found)


@dataclass(frozen=True)
class Count:
    """One grouped facet's count search."""

    facet: TermsFacet
    """As the search declared it: the key its result goes under."""
    counted: TermsFacet
    """As the backend reads it (rewritten: stored names, normalized values)."""
    others: Node | None
    """The other selections of its group, as one element."""
    spec: "SearchSpec"


@dataclass(frozen=True)
class Plan:
    """How a search with picked facets runs: ``main`` for the hits and the
    other facets, and one count search per grouped facet, all taken from
    ``counting`` rewritten once."""

    main: "Search[Any]"
    counting: "Search[Any]"
    """The search without paging, sorting or highlights, its facets kept so
    rewriting sees (and normalizes) their selections."""

    def counts(self, rewritten: "SearchSpec") -> tuple[Count, ...]:
        """The count searches, from ``counting``'s rewritten spec."""
        declared = dict(
            zip(
                (id(facet) for facet in rewritten.facets),
                self.counting.spec.facets,
                strict=True,
            )
        )
        found = []
        for path, group in _grouped(rewritten).items():
            for facet in group:
                spec = replace(
                    rewritten,
                    filters=(
                        *rewritten.filters,
                        *selection_filters(rewritten, leaving_out=facet),
                    ),
                    facets=(),
                    fields=(path,),
                )
                others = _within(path, [f for f in group if f is not facet])
                original = declared[id(facet)]
                assert isinstance(original, TermsFacet)
                found.append(Count(original, facet, others, spec))
        return tuple(found)

    def execute(self) -> "Results[Any]":
        return run(self._search())

    async def aexecute(self) -> "Results[Any]":
        return await arun(self._search())

    def _search(self) -> Steps["Results[Any]"]:
        backend = self.main.get_backend()
        index = self.main.stored_index()
        rewritten = yield Call(self.counting.rewritten, self.counting.arewritten)
        counts = self.counts(rewritten)
        if self.main.spec.snapshot is None:

            async def together() -> tuple["Results[Any]", list[FacetResult]]:
                main, found = await asyncio.gather(
                    self.main.aexecute(),
                    asyncio.gather(
                        *(arun(_count(backend, index, count)) for count in counts)
                    ),
                )
                return main, [result for result, _ in found]

            main, found = yield Call(
                lambda: (
                    self.main.execute(),
                    [run(_count(backend, index, count))[0] for count in counts],
                ),
                together,
            )
            return _merge(main, found)
        if backend.features.support(Feature.PAGINATION_SNAPSHOT) is Support.EMULATED:
            # The stored hits already exclude products that another choice
            # would admit. Save the facets at collection time, not on replay.
            spec = yield Call(self.main.rewritten, self.main.arewritten)
            main = yield from backend._snapshots.page(
                backend, index, spec, counts=counts
            )
            return self.main._annotate(main, backend.alias)
        main = yield Call(self.main.execute, self.main.aexecute)
        return (yield from counted(backend, index, main, counts))


def plan(search: "Search[Any]") -> Plan | None:
    """How to run ``search``; None when nothing needs picking."""
    spec = search.spec
    grouped = _grouped(spec)
    if not grouped:
        return None
    grouped_facets = {id(facet) for group in grouped.values() for facet in group}
    within = [
        node
        for path, group in grouped.items()
        if (node := _within(path, group)) is not None
    ]
    main = replace(
        spec,
        filters=(*spec.filters, *within),
        facets=tuple(f for f in spec.facets if id(f) not in grouped_facets),
    )
    limits = search.get_backend().features.limits
    counting = replace(
        spec,
        sort=(),
        boosts=(),
        highlight=(),
        snippets=None,
        collapse=None,
        after=None,
        after_sort="",
        snapshot=None,
        page=1,
        page_size=limits.page_size(
            min(FACET_SCAN, limits.max_total_hits or FACET_SCAN)
        ),
        cache=spec.cache and spec.snapshot is None,
    )
    return Plan(replace(search, spec=main), replace(search, spec=counting))


def counted(
    backend: "BaseBackend",
    index: type["Index"],
    results: "Results[Any]",
    counts: tuple[Count, ...],
) -> Steps["Results[Any]"]:
    # A point-in-time id can change with every request. Pass it on from
    # the main search through each facet and back to the caller's cursor.
    snapshot = results.spec.snapshot
    found = []
    for count in counts:
        result, snapshot = yield from _count(backend, index, count, snapshot)
        found.append(result)
    return _merge(
        replace(results, spec=replace(results.spec, snapshot=snapshot)), found
    )


def _count(
    backend: "BaseBackend",
    index: type["Index"],
    count: Count,
    snapshot: cursor.Snapshot | None = None,
) -> Steps[tuple[FacetResult, cursor.Snapshot | None]]:
    """The facet's values counted on the elements meeting the group's other
    selections: a product counts once per value one of its qualifying
    elements has."""
    facet, others = count.counted, count.others
    path, _dot, sub = facet.field.partition(".")
    test = (
        element_test(path, others.child)
        if isinstance(others, Within)
        else (lambda element: True)
    )
    tally: dict[Any, int] = {}
    page = replace(count.spec, snapshot=snapshot)
    seen = 0
    previous: set[str] = set()
    while True:
        found: Results[Any] = yield Call(
            lambda: backend.execute(index, page), lambda: backend.aexecute(index, page)
        )
        snapshot = found.spec.snapshot
        if not seen:
            total = found.total
        ids = {hit.id for hit in found.hits}
        if (
            not found.total_is_exact
            or found.total != total
            or len(found.hits) != min(page.page_size, total - seen)
            or len(ids) != len(found.hits)
            or not previous.isdisjoint(ids)
        ):
            raise UnsupportedFeature(
                f"pick_within() counts for {count.facet.field} with incomplete "
                "matches or an inexact total",
                backend=backend.alias,
                hint="Narrow the search with filters or try again when the index is stable.",
            )
        for hit in found.hits:
            values: set[Any] = set()
            for element in hit.doc._data.get(path) or ():
                if test(element):
                    value = element.get(sub)
                    for item in value if isinstance(value, list) else [value]:
                        if item is not None:
                            values.add(item)
            for value in values:
                tally[value] = tally.get(value, 0) + 1
        seen += len(found.hits)
        if seen == total:
            return _buckets(count, tally), snapshot
        previous = ids
        page = _following(backend, page, found, seen)


def _following(
    backend: "BaseBackend", page: "SearchSpec", found: "Results[Any]", seen: int
) -> "SearchSpec":
    # Native cursors can continue past a backend's offset window.
    features = backend.features
    key = found.hits[-1].sort_key
    scored = by_score(page)
    if (
        key is not None
        and features.support(Feature.PAGINATION_CURSOR) is Support.NATIVE
        and (
            not scored
            or features.support(Feature.PAGINATION_CURSOR_BY_RELEVANCE)
            is Support.NATIVE
        )
    ):
        return replace(
            page,
            snapshot=found.spec.snapshot,
            after=key,
            after_sort=cursor.sort_fingerprint(page.sort, scored),
        )
    limit = features.limits.max_total_hits
    size = page.page_size
    if limit is not None:
        if found.total > limit:
            raise UnsupportedFeature(
                f"pick_within() counts beyond {limit} matches",
                backend=backend.alias,
                hint="Narrow the search with filters or raise the backend's paging limit.",
            )
        if seen + size > limit:
            # Numbered pages must start exactly at `seen` and end within
            # the window, even when its size isn't a multiple of the batch.
            size = gcd(seen, limit)
    return replace(
        page,
        page=seen // size + 1,
        page_size=size,
        after=None,
        after_sort="",
        snapshot=found.spec.snapshot,
    )


def _buckets(count: Count, tally: dict[Any, int]) -> FacetResult:
    facet = count.counted
    chosen = set(facet.selected)
    ordered = nsmallest(
        facet.size, tally.items(), key=lambda item: (-item[1], str(item[0]))
    )
    buckets = [Bucket(value, tallied, value in chosen) for value, tallied in ordered]
    shown = {bucket.value for bucket in buckets}
    buckets += [
        Bucket(value, tally.get(value, 0), True)
        for value in facet.selected
        if value not in shown
    ]
    return FacetResult(count.facet.field, tuple(buckets))


def _merge(results: "Results[Any]", counted: Iterable[FacetResult]) -> "Results[Any]":
    """``results`` with the grouped facets' counts, selections marked (a
    selected value with no count left still shows, at 0)."""
    merged = dict(results.facets.items())
    for facet in counted:
        merged[facet.field] = facet
    return replace(results, facets=FacetResults(merged))
