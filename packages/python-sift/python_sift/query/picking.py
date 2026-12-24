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
  that colour. The engine lists the facet's most frequent values and then
  counts, in one more request, the products with an element that has each
  value and fits the other selections. Both take as long with ten products
  as with a million.

A facet's minimum and maximum (``stats``) are those of the matching products,
over all their elements.
"""

import asyncio
import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.facet_values import value_matches
from python_sift.backends.base.histograms import (
    check_bucket_count,
    edge,
    numeric_buckets,
)
from python_sift.backends.base.steps import Call, Steps, arun, lockstep, run
from python_sift.query import facets, hybrid
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.merging import merged
from python_sift.query.nodes import (
    And,
    Compare,
    Comparison,
    DocumentIds,
    Exists,
    Nearest,
    NearestText,
    Node,
    Range,
    Within,
)
from python_sift.results import Bucket, FacetResult, FacetResults, Stats

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query import cursor
    from python_sift.query.search import Search, SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

CANDIDATES = 100
"""Values counted within an element, or as many as the facet shows. The engine
lists them by how many products have them on any element, which is never less
than on a fitting one."""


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
            hits = yield Call(self.main.rewritten, self.main.arewritten)
            main, *found = yield from lockstep(
                [
                    backend._search_steps(index, hits),
                    *(_Counter(backend, index).count(count) for count in counts),
                ]
            )
            return _merge(self.main._annotate(main, backend.alias), found)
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
    counting = _counting(spec)
    return Plan(replace(search, spec=main), replace(search, spec=counting))


def _counting(spec: "SearchSpec") -> "SearchSpec":
    return replace(
        spec,
        sort=(),
        boosts=(),
        ranked=False,
        highlight=(),
        snippets=None,
        collapse=None,
        after=None,
        after_sort="",
        snapshot=None,
        page=1,
        page_size=1,
        cache=spec.cache and spec.snapshot is None,
    )


def grouped_field(spec: "SearchSpec", field: str) -> bool:
    """Whether the field's counts are of elements that fit other selections."""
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
    others = _within(path, _grouped(spec).get(path, []))
    wanted = max(size, CANDIDATES)
    listed = backend.facet_values(
        index, replace(narrowed, pick_within=()), field, prefix, wanted
    )
    if others is None:
        return listed[:size]
    facet = TermsFacet(field, size=size)
    count = Count(facet, facet, others, replace(_counting(narrowed), fields=(path,)))
    values = [bucket.value for bucket in listed]
    found = run(_Counter(backend, index).values(count, values))
    return [b for b in found.buckets if b.count and value_matches(b.value, prefix)]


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
    snapshot: "cursor.Snapshot | None" = None

    def _ask(self, spec: "SearchSpec", facet: Facet) -> Steps[FacetResult]:
        asked = replace(spec, facets=(facet,), snapshot=self.snapshot)
        found: Results[Any] = yield from self.backend._search_steps(self.index, asked)
        self.snapshot = found.spec.snapshot
        return found.facets[facet.field]

    def count(self, count: Count) -> Steps[FacetResult]:
        count = yield from self._prepared(count)
        facet = count.counted
        if count.others is None:
            # Nothing else is picked: any element with the value will do.
            result = yield from self._ask(count.spec, _on_its_own(facet))
        elif isinstance(facet, TermsFacet):
            size = max(facet.size, CANDIDATES)
            listing = TermsFacet(facet.field, size=size)
            listed = yield from self._ask(count.spec, listing)
            values = [bucket.value for bucket in listed.buckets]
            result = yield from self.values(count, values)
        elif isinstance(facet, RangeFacet):
            result = yield from self._ranges(count, facet)
        elif isinstance(facet, HistogramFacet):
            result = yield from self._histogram(count, facet)
        else:
            result = yield from self._ask(count.spec, facet)
        if isinstance(facet, RangeFacet):
            result = replace(
                result,
                buckets=tuple(
                    replace(bucket, selected=bucket.value in facet.selected)
                    for bucket in result.buckets
                ),
            )
        return replace(result, field=count.facet.field)

    def _prepared(self, count: Count) -> Steps[Count]:
        """``count`` over a search that can take more filters."""
        spec = count.spec
        if hybrid.find_hybrid(spec) is not None:
            # Facets count the text side of a hybrid search.
            spec, _ = hybrid.split(spec, 1)
        query = spec.query
        if isinstance(query, Nearest | NearestText) and self.backend.family in {
            "typesense"
        }:
            # Another filter would let other neighbours in.
            batch, limit = hybrid.window(self.backend)
            page = replace(spec, facets=(), fields=(), page_size=min(batch, query.k))
            first: Results[Any] = yield from self.backend._search_steps(
                self.index, page
            )
            near = yield from hybrid.collect(
                self.backend, self.index, page, first, query.k, limit
            )
            ids = DocumentIds(tuple(hit.id for hit in near))
            spec = replace(spec, query=None, filters=(ids,))
        return replace(count, spec=replace(spec, page=1, page_size=1))

    def _met(self, count: Count, conditions: Sequence[Node]) -> Steps[list[int]]:
        """How many products have an element fitting the other selections and
        each condition."""
        if not conditions:
            return []
        others = count.others
        assert isinstance(others, Within)
        within = tuple(
            Within(others.path, And((others.child, condition)))
            for condition in conditions
        )
        asked = ConditionsFacet(count.counted.field, within)
        found = yield from self._ask(count.spec, asked)
        return [bucket.count for bucket in found.buckets]

    def values(self, count: Count, listed: Sequence[Any]) -> Steps[FacetResult]:
        facet = count.counted
        assert isinstance(facet, TermsFacet)
        identity = self.backend.bucket_identity
        labels = {identity(value): value for value in listed}
        labels |= {identity(value): value for value in facet.selected}
        assert isinstance(count.others, Within)
        path = count.others.path
        usable: dict[Any, Node] = {}
        for value in labels.values():
            condition = Compare(facet.field, Comparison.EQ, value)
            if self.backend.can_filter(self.index, Within(path, condition)):
                usable[value] = condition
        counts = yield from self._met(count, tuple(usable.values()))
        found = FacetResult(
            facet.field,
            tuple(
                Bucket(value, n) for value, n in zip(usable, counts, strict=True) if n
            ),
        )
        return replace(merged(self.backend, facet, [found]), field=count.facet.field)

    def _ranges(self, count: Count, facet: RangeFacet) -> Steps[FacetResult]:
        conditions = [_between(facet.field, *bounds) for bounds in facet.ranges]
        counts = yield from self._met(count, conditions)
        stats: Stats | None = None
        if facet.stats:
            found = yield from self._ask(count.spec, StatsFacet(facet.field))
            stats = found.stats
        buckets = (Bucket(b, n) for b, n in zip(facet.ranges, counts, strict=True))
        return FacetResult(facet.field, tuple(buckets), stats)

    def _histogram(self, count: Count, facet: HistogramFacet) -> Steps[FacetResult]:
        found = yield from self._ask(count.spec, StatsFacet(facet.field))
        if found.stats is None or found.stats.min is None:
            return FacetResult(facet.field, ())
        spans = _spans(facet, found.stats, self.backend.alias)
        conditions = [_between(facet.field, low, high) for _, low, high in spans]
        counts = yield from self._met(count, conditions)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(key, n)
                for (key, _, _), n in zip(spans, counts, strict=True)
                if n
            ),
        )


def _on_its_own(facet: Facet) -> Facet:
    """``facet`` counted without being narrowed by its own selection."""
    if isinstance(facet, TermsFacet):
        return replace(facet, multi=True)
    if isinstance(facet, RangeFacet):
        return replace(facet, selected=())
    return facet


def _between(field: str, lower: Any, upper: Any) -> Node:
    if lower is None and upper is None:
        return Exists(field)
    return Range(field, gte=lower, lt=upper)


def _spans(
    facet: HistogramFacet, stats: Stats, backend: str
) -> list[tuple[Any, Any, Any]]:
    """Each bucket's key and bounds, from the smallest value to the largest."""
    low, high = stats.min, stats.max
    interval = facet.interval
    found: list[tuple[Any, Any, Any]] = []
    if isinstance(interval, CalendarInterval):
        timed = isinstance(low, dt.datetime)

        def day(value: Any) -> dt.date:
            return value.date() if isinstance(value, dt.datetime) else value

        def bound(value: dt.date) -> Any:
            if not timed:
                return value
            return dt.datetime(value.year, value.month, value.day, tzinfo=dt.UTC)

        start = interval.start(day(low))
        while start <= day(high):
            check_bucket_count(len(found) + 1, field=facet.field, backend=backend)
            following = interval.following(start)
            found.append((start, bound(start), bound(following)))
            start = following
        return found
    kind = type(low)
    buckets = numeric_buckets(
        float(low), float(high), float(interval), field=facet.field, backend=backend
    )
    for number in buckets:
        begin, end = edge(number, float(interval)), edge(number + 1, float(interval))
        whole = kind is int and float(interval).is_integer()
        key = int(begin) if whole else (kind(str(begin)) if kind is not int else begin)
        found.append((key, key, int(end) if whole else end))
    return found


def _merge(results: "Results[Any]", counted: Iterable[FacetResult]) -> "Results[Any]":
    """``results`` with the grouped facets' counts, selections marked (a
    selected value with no count left still shows, at 0)."""
    merged = dict(results.facets.items())
    for facet in counted:
        merged[facet.field] = facet
    return replace(results, facets=FacetResults(merged))
