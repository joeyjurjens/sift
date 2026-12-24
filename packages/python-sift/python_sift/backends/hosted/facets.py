"""Facets the hosted engines (Meilisearch, Typesense) don't count the way
sift asks, emulated alike.

Disjunctive facets take a query of their own, without their own selection.
Histogram, range and stats facets are counted with extra queries: those
that don't depend on anything go with the search; histogram buckets, which
need the field's bounds first, follow in a second round.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from python_sift.backends.hosted.numbers import (
    Span,
    facet_value,
    from_number,
    histogram_buckets,
    range_spans,
)
from python_sift.query.facets import (
    ConditionsFacet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.nodes import AnyOf, Node
from python_sift.results import Bucket, FacetResult, Stats
from python_sift.schema.fields import Field

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type Json = dict[str, Any]
type NumericFacet = HistogramFacet | RangeFacet | StatsFacet


def selections(spec: "SearchSpec", compile: Callable[[Node], str]) -> dict[str, str]:
    """Each terms facet's selection as a compiled filter, by field."""
    return {
        facet.field: compile(AnyOf(facet.field, facet.selected))
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.selected
    }


def split_terms(spec: "SearchSpec") -> tuple[list[TermsFacet], list[TermsFacet]]:
    """Terms facets the main query counts, and those needing a query of their
    own: multi-select ones with a selection, which mustn't narrow their own
    counts, and every one on a collapsed search, where the engine would
    count groups instead of documents."""
    terms = [facet for facet in spec.facets if isinstance(facet, TermsFacet)]
    if spec.collapse is not None:
        return [], terms
    own = [facet for facet in terms if facet.multi and facet.selected]
    return [facet for facet in terms if facet not in own], own


def narrowing(chosen: Mapping[str, str], facet: TermsFacet) -> list[str]:
    """The selections narrowing a facet's own query: all of them, but its
    own when it's multi-select."""
    return [
        clause
        for name, clause in chosen.items()
        if not (facet.multi and name == facet.field)
    ]


def terms_result(
    declared: Field[Any], facet: TermsFacet, counts: Mapping[str, int]
) -> FacetResult:
    """The most frequent values the engine counted (keyed by their string
    form), plus the selected ones, which stay listed even when rarer."""
    inner = declared.element
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    typed = {facet_value(inner, key): count for key, count in ranked}
    values = dict(list(typed.items())[: facet.size])
    for value in facet.selected:
        values.setdefault(value, typed.get(value, 0))
    chosen = set(facet.selected)
    return FacetResult(
        facet.field,
        tuple(Bucket(value, count, value in chosen) for value, count in values.items()),
    )


class RangeCounting(Protocol):
    """How an engine finds a field's bounds and counts spans of it."""

    def stats_query(self, field: str) -> Json: ...

    def bounds(self, field: str, response: Json) -> tuple[Any, Any] | None:
        """The stored minimum and maximum; None when no match has a value."""
        ...

    def count_queries(self, field: str, spans: Sequence[Span]) -> list[Json]: ...

    def condition_queries(self, conditions: Sequence[Node]) -> list[Json]:
        """A query per condition, counting the matches that also meet it."""
        ...

    def total(self, response: Json) -> int:
        """How many documents a counting query found."""
        ...

    def counts(
        self, field: str, spans: Sequence[Span], responses: Sequence[Json]
    ) -> list[int]:
        """Per span, how many matches fall in it, from ``count_queries``' responses."""
        ...


class NumericFacets:
    """A search's histogram, range and stats facets, counted in up to two
    rounds of queries: ``first()`` goes with the search, ``then()`` reads
    its responses and returns the histogram buckets' queries, ``finish()``
    reads those."""

    def __init__(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        engine: RangeCounting,
        *,
        backend: str,
    ) -> None:
        self.index = index
        self.engine = engine
        self.backend = backend
        self.facets: list[NumericFacet] = [
            facet
            for facet in spec.facets
            if isinstance(facet, HistogramFacet | RangeFacet | StatsFacet)
        ]
        self.conditions = [
            facet for facet in spec.facets if isinstance(facet, ConditionsFacet)
        ]
        self._met: dict[str, tuple[int, ...]] = {}
        self.with_stats = [
            facet
            for facet in self.facets
            if not isinstance(facet, RangeFacet) or facet.stats
        ]
        self._bounds: dict[str, tuple[Any, Any] | None] = {}
        self._spans: dict[str, list[Span]] = {}
        self._counts: dict[str, list[int]] = {}
        self._pending: list[tuple[str, int]] = []
        """Fields whose counts are asked for, with how many queries each takes."""

    def _declared(self, field: str) -> Field[Any]:
        return self.index.get_field(field).element

    def _count(self, field: str, spans: list[Span]) -> list[Json]:
        self._spans[field] = spans
        queries = self.engine.count_queries(field, spans)
        self._pending.append((field, len(queries)))
        return queries

    def _read_counts(self, responses: Sequence[Json]) -> None:
        position = 0
        for field, size in self._pending:
            taken = responses[position : position + size]
            self._counts[field] = self.engine.counts(field, self._spans[field], taken)
            position += size
        self._pending = []

    def first(self) -> list[Json]:
        queries = [
            query
            for facet in self.conditions
            for query in self.engine.condition_queries(facet.conditions)
        ]
        queries += [self.engine.stats_query(facet.field) for facet in self.with_stats]
        for facet in self.facets:
            if isinstance(facet, RangeFacet):
                spans = range_spans(self._declared(facet.field), facet.ranges)
                queries += self._count(facet.field, spans)
        return queries

    def then(self, responses: Sequence[Json]) -> list[Json]:
        responses = list(responses)
        for asked in self.conditions:
            size = len(asked.conditions)
            taken, responses = responses[:size], responses[size:]
            self._met[asked.field] = tuple(map(self.engine.total, taken))
        stats = len(self.with_stats)
        for facet, response in zip(self.with_stats, responses[:stats], strict=True):
            self._bounds[facet.field] = self.engine.bounds(facet.field, response)
        self._read_counts(responses[stats:])
        queries: list[Json] = []
        for facet in self.facets:
            found = self._bounds.get(facet.field)
            if isinstance(facet, HistogramFacet) and found is not None:
                spans = histogram_buckets(
                    self._declared(facet.field), facet, *found, backend=self.backend
                )
                queries += self._count(facet.field, spans)
        return queries

    def finish(self, responses: Sequence[Json]) -> dict[str, FacetResult]:
        self._read_counts(responses)
        results = {
            field: FacetResult(
                field, tuple(Bucket(n, count) for n, count in enumerate(counts))
            )
            for field, counts in self._met.items()
        }
        for facet in self.facets:
            buckets = [
                Bucket(span.key, count)
                for span, count in zip(
                    self._spans.get(facet.field, []),
                    self._counts.get(facet.field, []),
                    strict=True,
                )
            ]
            if isinstance(facet, HistogramFacet):
                nonempty = tuple(bucket for bucket in buckets if bucket.count)
                results[facet.field] = FacetResult(facet.field, nonempty)
                continue
            stats = None
            if facet.field in self._bounds:
                declared = self._declared(facet.field)
                low, high = self._bounds[facet.field] or (None, None)
                stats = Stats(from_number(declared, low), from_number(declared, high))
            results[facet.field] = FacetResult(facet.field, tuple(buckets), stats)
        return results
