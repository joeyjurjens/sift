"""The searches a search becomes, sent together in multi-search requests."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import facets
from python_sift.backends.hosted.numbers import Span
from python_sift.backends.hosted.text import finds_nothing
from python_sift.backends.typesense.compiler import NOTHING, FilterCompiler, text_params
from python_sift.backends.typesense.values import GEO_PREFIX, Json, attribute, joined
from python_sift.display import highlight
from python_sift.query.nodes import Node
from python_sift.query.sorting import SCORE
from python_sift.schema.fields import ListField

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_FACET_VALUES = 1_000_000
"""For range facets, which this also caps the distinct values of: all."""


def sort_by(index: type["Index"], spec: "SearchSpec") -> str | None:
    parts = []
    for item in spec.sort:
        direction = "desc" if item.descending else "asc"
        if item.field == SCORE:
            parts.append(f"_text_match:{direction}")
        elif item.origin is not None:
            lat, lon = item.origin
            parts.append(f"{GEO_PREFIX}{item.field}({lat!r}, {lon!r}):{direction}")
        else:
            name = attribute(index, item.field)
            parts.append(f"{name}(missing_values: last):{direction}")
    return ",".join(parts) or None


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

    def queries(self) -> list[Json]:
        return [self.main, *self.facets.values()]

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


def plan(index: type["Index"], spec: "SearchSpec", collection: str, alias: str) -> Plan:
    filters = FilterCompiler(index, alias)
    text = text_params(index, spec.query, alias)
    base = [filters.compile(node) for node in spec.filters]
    if finds_nothing(spec.query):
        base.append(NOTHING)
    chosen = facets.selections(spec, filters.compile)
    narrowed = joined([*base, *chosen.values()])
    common: Json = {"collection": collection, **text}
    # Typesense otherwise expands only a handful of matching terms, even
    # for a filter whose total it reports as exact.
    if any("*" in clause for clause in base):
        common["max_filter_by_candidates"] = MAX_FACET_VALUES
    if "true" in text.get("prefix", ""):
        common["max_candidates"] = MAX_FACET_VALUES
    if text.get("q", "*") != "*":
        common["stopwords"] = f"{collection}-stopwords"
    main: Json = {**common, "page": spec.page, "per_page": spec.page_size}
    if narrowed is not None:
        main["filter_by"] = narrowed
    if (sort := sort_by(index, spec)) is not None:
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
        main.update(group_by=spec.collapse, group_limit=1)
    result = Plan(main, common=common, narrowed=narrowed)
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
            return str(math.ceil(value)) if whole else repr(float(value))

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
