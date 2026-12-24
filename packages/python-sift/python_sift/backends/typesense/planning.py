"""The searches a search becomes, sent together in multi-search requests."""

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import boosts, facets
from python_sift.backends.hosted.numbers import Span
from python_sift.backends.hosted.text import finds_nothing
from python_sift.backends.typesense.compiler import (
    NOTHING,
    VECTOR_EF,
    FilterCompiler,
    text_params,
)
from python_sift.backends.typesense.values import (
    GEO_PREFIX,
    MAX_OPERATIONS,
    Json,
    attribute,
    joined,
    literal,
    operations,
)
from python_sift.display import highlight
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import ranking
from python_sift.query.nodes import Exists, Nearest, NearestText, Node, StartsWith
from python_sift.query.sorting import SCORE, Sort
from python_sift.schema.fields import ListField

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_FACET_VALUES = 1_000_000
"""For range facets, which this also caps the distinct values of: all."""


MAX_SORT_KEYS = 3
_LOG_SCALE = 1_000_000
"""Typesense's sort scores are whole numbers."""


def _direction(descending: bool) -> str:
    return "desc" if descending else "asc"


def _by_distance(field: str, origin: tuple[float, float], direction: str) -> str:
    lat, lon = origin
    return f"{GEO_PREFIX}{field}({lat!r}, {lon!r}):{direction}"


def sort_by(
    index: type["Index"], spec: "SearchSpec", filters: FilterCompiler
) -> str | None:
    boosted = boosts.ordering(spec)
    order = spec.sort or ((Sort(SCORE, descending=True),) if boosted else ())
    parts: list[str] = []
    for item in order:
        direction = _direction(item.descending)
        if item.field == SCORE:
            parts += _by_relevance(index, spec, boosted, filters, item.descending)
        elif item.origin is not None:
            parts.append(_by_distance(item.field, item.origin, direction))
        else:
            name = attribute(index, item.field)
            parts.append(f"{name}(missing_values: last):{direction}")
    if boosted and len(parts) > MAX_SORT_KEYS:
        raise UnsupportedFeature(
            f"boosts and an order that take {len(parts)} sort keys together",
            backend=filters.alias,
            hint=f"Typesense sorts by at most {MAX_SORT_KEYS}: relevance, all "
            "conditions, a boost by value and each other field take one each.",
        )
    return ",".join(parts) or None


def _by_relevance(
    index: type["Index"],
    spec: "SearchSpec",
    boosted: Sequence[ranking.AnyBoost],
    filters: FilterCompiler,
    descending: bool,
) -> list[str]:
    """Typesense's score packs how a document matches into bits, so it can't
    be multiplied: boosts order the documents whose score is the same.

    Its buckets (``_text_match(buckets: 10)``) would let them reach further,
    but those hold a number of hits, whatever these score: with few good
    matches a poor one shares their bucket, and any factor lifts it over them.
    """
    _, query = ranking.without_pins(spec.query)
    direction = _direction(descending)
    if not boosted:
        return [f"_text_match:{direction}"]
    lifts = _lifts(index, boosted, filters, descending)
    if isinstance(query, Nearest | NearestText):
        # Hardly two distances are the same. The k nearest are all near, so
        # there the distance decides between equally boosted ones.
        return [*lifts, f"_vector_distance:{_direction(not descending)}"]
    return lifts if ranking.unscored(query) else [f"_text_match:{direction}", *lifts]


def _lifts(
    index: type["Index"],
    boosted: Sequence[ranking.AnyBoost],
    filters: FilterCompiler,
    descending: bool,
) -> list[str]:
    """The boosts as sort keys. A document gets the score of the first
    expression it matches, so the largest combinations of conditions come
    first, and logarithms keep a product of factors in order."""
    direction = _direction(descending)
    parts: list[str] = []
    factors = boosts.factors(boosted, _condition(filters))
    if factors:
        _check_operations(factors, filters.alias)
        scores = (
            f"({' && '.join(f'({clause})' for clause in met)})"
            f":{round(math.log(factor) * _LOG_SCALE)}"
            for met, factor in boosts.combined(factors)
            if met
        )
        parts.append(f"_eval([{', '.join(scores)}]):{direction}")
    for boost in ranking.by_value(boosted):
        # One value lifts in its own order, whatever its weight is.
        if isinstance(boost, ranking.DistanceBoost):
            nearest = _direction(not descending)
            parts.append(_by_distance(boost.field, boost.origin, nearest))
            continue
        missing = "last" if descending else "first"
        name = attribute(index, boost.field)
        parts.append(f"{name}(missing_values: {missing}):{direction}")
    return parts


def _check_operations(clauses: Iterable[str], alias: str) -> None:
    """The documents that meet every condition are scored by one expression
    of all of them, which Typesense keeps to ``MAX_OPERATIONS``."""
    count = sum(operations(clause) + 1 for clause in clauses) - 1
    if count > MAX_OPERATIONS:
        raise UnsupportedFeature(
            f"boosting by conditions of {(count + 1) // 2} comparisons together",
            backend=alias,
            hint=f"The maximum is {(MAX_OPERATIONS + 1) // 2}; any_of() counts as "
            "one, however many values it has.",
        )


def _condition(filters: FilterCompiler) -> Callable[[Node], str]:
    def compiled(condition: Node) -> str:
        if any(isinstance(node, StartsWith) for node in condition.walk()):
            raise UnsupportedFeature(
                "boosting by startswith()",
                backend=filters.alias,
                hint="Typesense tests only a few of the values a prefix stands "
                "for when it sorts. Boost by whole values.",
            )
        return filters.compile(condition)

    return compiled


@dataclass
class Plan:
    """The main search plus one per terms facet that can't be counted by it
    (``hosted.facets.split_terms``)."""

    main: Json
    common: Json
    """The collection and text parameters, for follow-up searches."""
    narrowed: str | None
    """Filters plus facet selections, for follow-up searches."""
    facets: dict[str, Json] = field(default_factory=dict)
    groups: list[Json] = field(default_factory=list)
    """Counts for the number of groups of a collapsed search: the different
    values with all matches, and the matches that have one."""

    def queries(self) -> list[Json]:
        return [self.main, *self.groups, *self.facets.values()]

    def counting(self) -> Json:
        """Count every match, including curated hits outside the text query."""
        query = {**self.common, "per_page": 0, "highlight_fields": "none"}
        if query.get("q") == "*":
            # Pins that pass the filters already match here. Sent along,
            # Typesense counts every document in a range twice and takes the
            # minimum and maximum from the pins alone.
            query.pop("pinned_hits", None)
            query.pop("filter_curated_hits", None)
        if self.narrowed is not None:
            query["filter_by"] = self.narrowed
        return query


def plan(
    index: type["Index"],
    spec: "SearchSpec",
    collection: str,
    alias: str,
    vector_ef: int = VECTOR_EF,
) -> Plan:
    filters = FilterCompiler(index, alias)
    text = text_params(index, spec.query, alias, vector_ef)
    base = [filters.compile(node) for node in spec.filters]
    if finds_nothing(spec.query):
        base.append(NOTHING)
    chosen = facets.selections(spec, filters.compile)
    common: Json = {"collection": collection, **text}
    # Typesense otherwise expands only a handful of matching terms, even
    # for a filter whose total it reports as exact.
    if any("*" in clause for clause in base):
        common["max_filter_by_candidates"] = MAX_FACET_VALUES
    narrowed = joined([*base, *chosen.values()])
    if "true" in text.get("prefix", ""):
        common["max_candidates"] = MAX_FACET_VALUES
    if text.get("q", "*") != "*":
        common["stopwords"] = f"{collection}-stopwords"
    main: Json = {**common, "page": spec.page, "per_page": spec.page_size}
    if narrowed is not None:
        main["filter_by"] = narrowed
    if (sort := sort_by(index, spec, filters)) is not None:
        main["sort_by"] = sort
    if spec.fields is not None:
        main["include_fields"] = ",".join(["id", *spec.fields])
    if spec.highlight:
        names = ",".join(spec.highlight)
        main.update(
            highlight_fields=names,
            highlight_full_fields=names,
            highlight_start_tag=highlight.START,
            highlight_end_tag=highlight.END,
        )
    else:
        main["highlight_fields"] = "none"
    plain, separate = facets.split_terms(spec)
    if plain:
        main["facet_by"] = ",".join(facet.field for facet in plain)
        main["max_facet_values"] = max(facet.size for facet in plain)
    if spec.collapse is not None:
        # Typesense makes one group of all documents without a value.
        main.update(group_by=spec.collapse, group_limit=1, group_missing_values=False)
    result = Plan(main, common=common, narrowed=narrowed)
    # A filter on the value would let other neighbours in.
    if spec.collapse is not None and "vector_query" not in common:
        values = {
            **result.counting(),
            "facet_by": spec.collapse,
            "facet_strategy": "exhaustive",
            "max_facet_values": 1,
        }
        result.groups = [values, valued(filters, spec.collapse, values)]
    for facet in separate:
        query = {
            **result.counting(),
            "facet_by": facet.field,
            "max_facet_values": facet.size,
        }
        query.pop("filter_by", None)
        if (
            narrowed_others := joined([*base, *facets.narrowing(chosen, facet)])
        ) is not None:
            query["filter_by"] = narrowed_others
        result.facets[facet.field] = query
    return result


def valued(filters: FilterCompiler, field: str, counted: Json) -> Json:
    """``counted`` for the matches with a value of ``field`` alone."""
    left_out = ("facet_by", "facet_strategy", "max_facet_values")
    query = {name: value for name, value in counted.items() if name not in left_out}
    clauses = [query.get("filter_by"), filters.compile(Exists(field))]
    return {**query, "filter_by": joined(clauses)}


class RangeCounting:
    """Numeric facets on Typesense: bounds from a facet's ``stats``, and one
    range facet per field counting all its spans. Ranges of a list field's
    values are filters, each counted by a search of its own: Typesense only
    counts ranges of fields it can sort by."""

    def __init__(
        self, index: type["Index"], search_plan: Plan, filters: FilterCompiler
    ) -> None:
        self.index = index
        self.plan = search_plan
        self.filters = filters

    def _filtered(self, clause: str) -> Json:
        query = self.plan.counting()
        return {**query, "filter_by": joined([query.get("filter_by"), clause])}

    def condition_queries(self, conditions: Sequence[Node]) -> list[Json]:
        return [
            self._filtered(self.filters.compile(condition)) for condition in conditions
        ]

    def total(self, response: Json) -> int:
        return response["found"]

    def stats_query(self, field: str) -> Json:
        return {**self.plan.counting(), "facet_by": attribute(self.index, field)}

    def bounds(self, field: str, response: Json) -> tuple[Any, Any] | None:
        entry = next(iter(response.get("facet_counts") or []), {})
        found = entry.get("stats") or {}
        return (found["min"], found.get("max")) if "min" in found else None

    def count_queries(self, field: str, spans: Sequence[Span]) -> list[Json]:
        if not spans:
            return []
        if isinstance(self.index.get_field(field), ListField):
            return [
                self._filtered(self.filters.span(field, span.lower, span.upper))
                for span in spans
            ]
        whole = self.index.get_field(field).element.type_name not in (
            "decimal",
            "float",
        )

        def bound(value: float | None) -> str:
            # Lower bounds are inclusive and upper ones exclusive, so on
            # whole numbers both round up: [89.5, 120.5) holds 90 to 120.
            if value is None:
                return ""
            return literal(math.ceil(value) if whole else float(value))

        ranges = ", ".join(
            f"b{n}:[{bound(span.lower)}, {bound(span.upper)}]"
            for n, span in enumerate(spans)
        )
        return [
            {
                **self.plan.counting(),
                "facet_by": f"{attribute(self.index, field)}({ranges})",
                "max_facet_values": MAX_FACET_VALUES,
            }
        ]

    def counts(
        self, field: str, spans: Sequence[Span], responses: Sequence[Json]
    ) -> list[int]:
        if not responses:
            return [0] * len(spans)
        if isinstance(self.index.get_field(field), ListField):
            return [self.total(response) for response in responses]
        entry = next(iter(responses[0].get("facet_counts") or []), {})
        found = {item["value"]: item["count"] for item in entry.get("counts", [])}
        return [found.get(f"b{n}", 0) for n in range(len(spans))]
