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
  costs one search, in pages of up to ``FACET_SCAN`` products. If more
  than ``MAX_HITS`` match, or the engine can't return all of them, sift
  refuses to report partial counts.
"""

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from heapq import nsmallest
from math import gcd
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.facet_values import value_matches
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import cursor, facets, hybrid, ranking
from python_sift.query.evaluate import element_test, stored_values
from python_sift.query.facets import FACET_SCAN, Facet, RangeFacet, TermsFacet
from python_sift.query.nodes import (
    And,
    Hybrid,
    Nearest,
    NearestText,
    Node,
    Within,
)
from python_sift.query.sorting import by_score
from python_sift.results import Bucket, FacetResult, FacetResults

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.backends.memory import Row
    from python_sift.query.search import Search, SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

MAX_HITS = 10_000
"""Matches per facet, before its own selection narrows the search."""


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


def _grouped(spec: "SearchSpec") -> dict[str, list[Facet]]:
    """The facets each picked field groups, when one has a selection."""
    found: dict[str, list[Facet]] = {}
    for path in spec.pick_within:
        group = [facet for facet in spec.facets if facet.field.startswith(f"{path}.")]
        if any(isinstance(f, TermsFacet | RangeFacet) and f.selected for f in group):
            found[path] = group
    return found


def _within(path: str, group: Sequence[Facet]) -> Node | None:
    """One element holding every selection of ``group``."""
    parts = facets.selection_filters(group)
    if not parts:
        return None
    return Within(path, parts[0] if len(parts) == 1 else And(parts))


def selection_filters(
    spec: "SearchSpec", *, leaving_out: Facet | None = None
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

    facet: Facet
    """As the search declared it: the key its result goes under."""
    counted: Facet
    """As the backend reads it (rewritten: stored names, normalized values)."""
    others: Node | None
    """The other selections of its group, as one element."""
    spec: "SearchSpec"
    prefix: str = ""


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
            tasks = [_Counter(backend, index).count(count) for count in counts]

            async def together() -> "Results[Any]":
                main, found = await asyncio.gather(
                    self.main.aexecute(),
                    asyncio.gather(*(arun(task) for task in tasks)),
                )
                return _merge(main, found)

            return (
                yield Call(
                    lambda: _merge(self.main.execute(), map(run, tasks)), together
                )
            )
        if backend.features.support(Feature.PAGINATION_SNAPSHOT) is Support.EMULATED:
            # The stored hits already exclude products that another choice
            # would admit. Save the facets at collection time, not on replay.
            spec = yield Call(self.main.rewritten, self.main.arewritten)
            main = yield from backend._snapshots.page(
                backend, index, spec, counts=counts
            )
            return self.main._annotate(main, backend.alias)
        main = yield Call(self.main.execute, self.main.aexecute)
        opened = self.main.spec.snapshot.id is None
        return (yield from counted(backend, index, main, counts, opened=opened))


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
    counting = _counting(search.get_backend(), spec)
    return Plan(replace(search, spec=main), replace(search, spec=counting))


def _counting(backend: "BaseBackend", spec: "SearchSpec") -> "SearchSpec":
    features = backend.features
    limits = features.limits
    limit = min(MAX_HITS, limits.max_total_hits or MAX_HITS)
    size = limits.page_size(min(FACET_SCAN, limit))
    if limits.max_total_hits is not None:
        # Spread the hits over whole pages so only a small remainder can
        # need a different page size at the end of the engine's window.
        size = limit // -(-limit // size)
    return replace(
        spec,
        sort=(),
        # Keep the native order across counting pages without reranking all
        # matches on every page for engines that emulate boosts.
        boosts=ranking.for_counts(features, spec.boosts),
        highlight=(),
        snippets=None,
        collapse=None,
        after=None,
        after_sort="",
        snapshot=None,
        page=1,
        page_size=size,
        cache=spec.cache and spec.snapshot is None,
    )


def grouped_field(spec: "SearchSpec", field: str) -> bool:
    """Whether the field's counts come from elements of the full ranking."""
    return field.partition(".")[0] in _grouped(spec)


def facet_values(
    backend: "BaseBackend",
    index: type["Index"],
    spec: "SearchSpec",
    narrowed: "SearchSpec",
    field: str,
    prefix: str,
    size: int,
) -> list[Bucket]:
    """Only matching elements contribute when another facet picks a variant."""
    path = field.partition(".")[0]
    group = _grouped(spec).get(path, [])
    facet = TermsFacet(field, size=size)
    page = replace(_counting(backend, narrowed), fields=(path,))
    count = Count(facet, facet, _within(path, group), page, prefix)
    return list(run(_Counter(backend, index).count(count)).buckets)


def counted(
    backend: "BaseBackend",
    index: type["Index"],
    results: "Results[Any]",
    counts: tuple[Count, ...],
    *,
    opened: bool = False,
) -> Steps["Results[Any]"]:
    # A point-in-time id can change with every request. Pass it on from
    # the main search through each facet and back to the caller's cursor.
    counter = _Counter(backend, index, results.spec.snapshot)
    try:
        found = []
        for count in counts:
            found.append((yield from counter.count(count)))
        spec = replace(results.spec, snapshot=counter.snapshot)
        return _merge(replace(results, spec=spec), found)
    except (Exception, asyncio.CancelledError) as error:
        snapshot = counter.snapshot
        if opened and snapshot is not None and snapshot.id is not None:
            yield from backend.release_snapshot(snapshot, error)
        raise


@dataclass
class _Counter:
    backend: "BaseBackend"
    index: type["Index"]
    snapshot: cursor.Snapshot | None = None

    def count(self, count: Count) -> Steps[FacetResult]:
        tally = yield from self._tally(count, cache=count.spec.cache)
        if tally is None:
            # Pages cached on opposite sides of a write will keep disagreeing.
            tally = yield from self._tally(count, cache=False)
        if tally is None:
            raise self._refuse(count, "incomplete or changing matches")
        return tally

    def _refuse(self, count: Count, reason: str) -> UnsupportedFeature:
        hint = "Narrow the search with filters or remove pick_within()."
        query = count.spec.query
        if query is not None:
            for node in query.walk():
                if isinstance(node, Hybrid | Nearest | NearestText):
                    kind = "hybrid" if isinstance(node, Hybrid) else "nearest"
                    hint = (
                        f"The {kind} search must return every match for exact counts. "
                        "Narrow the search with filters or use a text-only query."
                    )
                    break
        return UnsupportedFeature(
            f"pick_within() counts for {count.facet.field} with {reason}",
            backend=self.backend.alias,
            hint=hint,
        )

    def _tally(self, count: Count, *, cache: bool) -> Steps[FacetResult | None]:
        """One count per product and value on qualifying elements. None
        means the pages didn't add up, so the search can be tried again."""
        path, _dot, sub = count.counted.field.partition(".")
        test = (
            element_test(path, count.others.child, self.backend.bucket_identity)
            if isinstance(count.others, Within)
            else (lambda element: True)
        )
        tally: dict[Any, int] = {}
        identity = self.backend.bucket_identity
        facet = count.counted
        labels = (
            {identity(value): value for value in facet.selected}
            if isinstance(facet, TermsFacet)
            else {}
        )
        rows: list[Row] = []
        page = replace(count.spec, snapshot=self.snapshot, cache=cache)
        seen: set[str] = set()
        while True:
            found: Results[Any] = yield Call(
                lambda: self.backend.execute(self.index, page),
                lambda: self.backend.aexecute(self.index, page),
            )
            self.snapshot = found.spec.snapshot
            if not found.total_is_exact:
                raise self._refuse(count, "an inexact total")
            if not seen:
                total = found.total
                if total > MAX_HITS:
                    raise self._refuse(count, f"over {MAX_HITS} matches")
            if found.total != total or len(found.hits) != min(
                page.page_size, total - len(seen)
            ):
                return None
            for hit in found.hits:
                if hit.id in seen:
                    return None
                seen.add(hit.id)
                values = [
                    item
                    for element in hit.doc._data.get(path) or ()
                    if test(element)
                    for item in stored_values(element.get(sub))
                    if item is not None
                ]
                if not isinstance(facet, TermsFacet):
                    if values:
                        rows.append((hit.id, {facet.field: values}, None))
                    continue
                keys = set()
                for item in values:
                    key = identity(item)
                    keys.add(key)
                    if not count.prefix or value_matches(item, count.prefix):
                        labels.setdefault(key, item)
                for key in keys:
                    tally[key] = tally.get(key, 0) + 1
            if len(seen) == total:
                if isinstance(facet, TermsFacet):
                    return _buckets(
                        count,
                        {labels[key]: n for key, n in tally.items() if key in labels},
                    )
                from python_sift.backends.memory import MemoryBackend

                result = MemoryBackend.count_facet(facet, rows, {})
                if isinstance(facet, RangeFacet):
                    result = replace(
                        result,
                        buckets=tuple(
                            replace(b, selected=b.value in facet.selected)
                            for b in result.buckets
                        ),
                    )
                return replace(result, field=count.facet.field)
            page = _following(self.backend, page, found, len(seen))


def _following(
    backend: "BaseBackend", page: "SearchSpec", found: "Results[Any]", seen: int
) -> "SearchSpec":
    # Native cursors can continue past a backend's offset window.
    features = backend.features
    key = found.hits[-1].sort_key
    scored = by_score(page)
    if (
        key is not None
        and hybrid.find_hybrid(page) is None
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
    assert isinstance(facet, TermsFacet)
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
