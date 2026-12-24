"""Elasticsearch-family responses as sift results."""

import datetime as dt
from dataclasses import replace
from functools import cmp_to_key
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import variants
from python_sift.backends.esfamily.compiler import STAT_FORMATS
from python_sift.backends.esfamily.mapping import Json, native_variants
from python_sift.display import highlight
from python_sift.exceptions import InvalidCursor
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.sorting import by_score
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from python_sift.schema.fields import Field
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

# Terms buckets of these types are read from key_as_string, not the raw key.
_STRING_KEYS = {"boolean", "date", "datetime"}


def expired_snapshot() -> InvalidCursor:
    return InvalidCursor(
        "This cursor's snapshot has expired; start again from the first page "
        "(or keep it open longer with snapshot(keep_alive=...))."
    )


def parse_response[I: "Index"](
    index: type[I], spec: "SearchSpec", body: Json
) -> "Results[I]":
    natives = native_variants(index)
    typed = highlight.Typed.of(spec.query)
    hits = tuple(
        Hit(
            id=hit["_id"],
            doc=index.from_document(
                Document(
                    hit["_id"],
                    variants.filled(index, index.from_json(hit["_source"]), natives),
                )
            ),
            score=hit.get("_score") if by_score(spec) else None,
            sort_key=tuple(hit["sort"]) if "sort" in hit else None,
            highlights={
                name: tuple(
                    part
                    for fragment in fragments
                    for part in highlight.fragments(fragment, spec.snippets, typed)
                )
                for name, fragments in hit.get("highlight", {}).items()
            },
        )
        for hit in body["hits"]["hits"]
    )
    total: Json = body["hits"]["total"]
    if spec.collapse is not None:
        groups = body["aggregations"]["sift_groups"]["count"]["value"]
        # Cardinality is approximate on large sets.
        total = {"value": groups, "relation": "gte"}
    aggregations = body.get("aggregations", {})
    facets = {
        facet.field: _facet_result(index, facet, aggregations[f"facet_{facet.field}"])
        for facet in spec.facets
    }
    return Results(
        index=index,
        spec=spec,
        hits=hits,
        total=total["value"],
        total_is_exact=total["relation"] == "eq",
        facets=FacetResults(facets),
        raw=body,
    )


def joined[I: "Index"](
    spec: "SearchSpec", groups: Results[I], alone: Results[I]
) -> Results[I]:
    """One page of the groups and of the documents that are one by themselves,
    both from the first hit on, in the order the engine gave each."""
    descending = [item.descending for item in spec.sort] or [True] * by_score(spec)

    def compare(one: Hit[I], other: Hit[I]) -> int:
        assert one.sort_key is not None and other.sort_key is not None
        # The id comes last, ascending.
        for a, b, down in zip(
            one.sort_key, other.sort_key, [*descending, False], strict=False
        ):
            if a == b:
                continue
            if a is None or b is None:
                return 1 if a is None else -1
            # A missing distance is "Infinity", between numbers.
            if isinstance(a, str) != isinstance(b, str):
                a, b = float(a), float(b)
            return -1 if (a > b if down else a < b) else 1
        return 0

    hits = sorted((*groups.hits, *alone.hits), key=cmp_to_key(compare))
    start = (spec.page - 1) * spec.page_size
    return replace(
        groups,
        hits=tuple(hits[start : start + spec.page_size]),
        total=groups.total + alone.total,
        facets=alone.facets,
        raw=[groups.raw, alone.raw],
    )


def _stat(element: Field[Any], stats: Json, key: str) -> Any:
    if stats.get(key) is None:
        return None
    if element.type_name in STAT_FORMATS:
        return element.from_json(stats[f"{key}_as_string"])
    if element.type_name == "integer":
        return int(stats[key])
    return (
        element.decode(str(stats[key]))
        if element.type_name == "decimal"
        else stats[key]
    )


def _facet_result(index: type["Index"], facet: Facet, aggregation: Json) -> FacetResult:
    element = index.get_field(facet.field).element
    raw_stats = aggregation.get("stats")
    stats = (
        Stats(_stat(element, raw_stats, "min"), _stat(element, raw_stats, "max"))
        if raw_stats is not None
        else None
    )
    if isinstance(facet, StatsFacet):
        return FacetResult(facet.field, (), stats)
    if isinstance(facet, RangeFacet):
        keyed = aggregation["values"]["buckets"]
        return FacetResult(
            facet.field,
            tuple(
                Bucket(bounds, keyed[f"r{n}"]["doc_count"])
                for n, bounds in enumerate(facet.ranges)
            ),
            stats,
        )
    raw_buckets = aggregation["values"]["buckets"]
    if isinstance(facet, ConditionsFacet):
        return FacetResult(
            facet.field,
            tuple(
                Bucket(n, raw_buckets[f"c{n}"]["doc_count"])
                for n in range(len(facet.conditions))
            ),
        )
    if isinstance(facet, HistogramFacet):
        return FacetResult(
            facet.field,
            tuple(
                Bucket(_histogram_key(element, facet, bucket), bucket["doc_count"])
                for bucket in raw_buckets
            ),
        )
    assert isinstance(facet, TermsFacet)
    counts: dict[Any, int] = {}
    for bucket in raw_buckets:
        key = (
            bucket["key_as_string"]
            if element.type_name in _STRING_KEYS
            else bucket["key"]
        )
        counts[element.from_json(key)] = bucket["doc_count"]
    selected_counts = aggregation.get("selected", {}).get("buckets", {})
    for position, value in enumerate(facet.selected):
        counts.setdefault(
            value, selected_counts.get(str(position), {}).get("doc_count", 0)
        )
    selected = set(facet.selected)
    return FacetResult(
        facet.field,
        tuple(
            Bucket(value, count, value in selected) for value, count in counts.items()
        ),
    )


def _histogram_key(element: Field[Any], facet: HistogramFacet, bucket: Json) -> Any:
    if isinstance(facet.interval, CalendarInterval):
        return dt.date.fromisoformat(bucket["key_as_string"])
    key = bucket["key"]
    if element.type_name == "integer" and float(facet.interval).is_integer():
        return int(key)
    return element.decode(key) if element.type_name == "decimal" else float(key)
