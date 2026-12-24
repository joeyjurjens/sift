"""Solr's JSON responses as sift results."""

import json
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import variants
from python_sift.backends.solr.schema import SOURCE_FIELD
from python_sift.backends.solr.values import Json, from_solr, solr_name
from python_sift.display import highlight
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.sorting import SCORE, by_score
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from python_sift.schema.fields import Field
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def _sort_readers(
    index: type["Index"], spec: "SearchSpec"
) -> list[Callable[[Json], Any]]:
    """Per sort key, how a returned document's value is read for cursors."""
    if not spec.sort:
        return [lambda doc: doc.get("score")] if by_score(spec) else []
    readers: list[Callable[[Json], Any]] = []
    for item in spec.sort:
        if item.field == SCORE:
            readers.append(lambda doc: doc.get("score"))
        elif item.origin is not None:
            readers.append(lambda doc: None)  # the distance; Solr's cursor holds it
        else:
            declared, name = index.get_field(item.field), solr_name(item.field)
            readers.append(
                lambda doc, declared=declared, name=name: _cursor_value(
                    declared, doc.get(name)
                )
            )
    return readers


def _cursor_value(declared: Field[Any], value: Any) -> Any:
    """A sort value as cursors carry it: what filters compare it with."""
    if value is None:
        return None
    return declared.element.to_json(from_solr(declared, value))


def parse_response[I: "Index"](
    index: type[I], spec: "SearchSpec", body: Json
) -> "Results[I]":
    highlighting = body.get("highlighting", {})
    docs = body["response"]["docs"]
    natives = variants.native_variants(index)
    readers = _sort_readers(index, spec)
    next_mark = body.get("nextCursorMark")
    typed = highlight.Typed.of(spec.query)
    hits = []
    for position, doc in enumerate(docs):
        doc_id = str(doc["id"])
        source = json.loads(doc[SOURCE_FIELD])
        # The last hit's key ends in Solr's cursor mark, which continues
        # after it; the others end in their id.
        last = position == len(docs) - 1 and next_mark is not None
        sort_key = (*(read(doc) for read in readers), next_mark if last else doc_id)
        fragments = highlighting.get(doc_id, {})
        hits.append(
            Hit(
                id=doc_id,
                doc=index.from_document(
                    Document(
                        doc_id,
                        variants.filled(index, index.from_json(source), natives),
                    )
                ),
                score=doc.get("score") if by_score(spec) else None,
                sort_key=sort_key,
                highlights={
                    name: tuple(
                        part
                        for fragment in fragments.get(solr_name(name), [])
                        if highlight.has_match(fragment)
                        for part in highlight.fragments(fragment, spec.snippets, typed)
                    )
                    for name in spec.highlight
                    if fragments.get(solr_name(name))
                },
            )
        )
    raw_facets = body.get("facets", {})
    return Results(
        index=index,
        spec=spec,
        hits=tuple(hits),
        total=int(body["response"]["numFound"]),
        total_is_exact=body["response"].get("numFoundExact", True),
        facets=FacetResults(
            {
                facet.field: facet_result(index, facet, raw_facets)
                for facet in spec.facets
            }
        ),
        raw=body,
    )


def facet_result(index: type["Index"], facet: Facet, raw: Json) -> FacetResult:
    declared = index.get_field(facet.field)
    if isinstance(facet, TermsFacet):
        buckets = raw.get(f"facet_{facet.field}", {}).get("buckets", [])
        counts = {from_solr(declared, b["val"]): int(b["count"]) for b in buckets}
        for n, value in enumerate(facet.selected):
            selected = raw.get(f"sel_{n}_{facet.field}", {})
            counts.setdefault(value, int(selected.get("count", 0)))
        chosen = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(value, count, value in chosen) for value, count in counts.items()
            ),
        )
    if isinstance(facet, ConditionsFacet):
        return FacetResult(
            facet.field,
            tuple(
                Bucket(n, int(raw.get(f"c{n}_{facet.field}", {}).get("count", 0)))
                for n in range(len(facet.conditions))
            ),
        )
    stats = None
    if f"min_{facet.field}" in raw or f"max_{facet.field}" in raw:
        stats = Stats(
            from_solr(declared, raw.get(f"min_{facet.field}")),
            from_solr(declared, raw.get(f"max_{facet.field}")),
        )
    if isinstance(facet, StatsFacet):
        return FacetResult(facet.field, (), stats)
    if isinstance(facet, RangeFacet):
        return FacetResult(
            facet.field,
            tuple(
                Bucket(bounds, int(raw.get(f"r{n}_{facet.field}", {}).get("count", 0)))
                for n, bounds in enumerate(facet.ranges)
            ),
            stats,
        )
    return FacetResult(facet.field, ())


def with_histograms[I: "Index"](
    index: type[I], spec: "SearchSpec", results: "Results[I]", body: Json
) -> "Results[I]":
    """``results`` with the histograms ``body`` (the second response) counted."""
    found = dict(results.facets)
    for facet in spec.facets:
        if isinstance(facet, HistogramFacet):
            raw = body.get("facets", {}).get(f"facet_{facet.field}")
            found[facet.field] = _histogram_result(index, facet, raw)
    return replace(results, facets=FacetResults(found))


def _histogram_result(
    index: type["Index"], facet: HistogramFacet, raw: Json | None
) -> FacetResult:
    declared = index.get_field(facet.field)
    kind = declared.element.type_name
    buckets = []
    for bucket in (raw or {}).get("buckets", []):
        if not bucket["count"]:
            continue
        value = bucket["val"]
        if isinstance(facet.interval, CalendarInterval):
            key: Any = from_solr(declared, value)
            if kind == "datetime":
                key = key.date()
        elif kind == "integer" and float(facet.interval).is_integer():
            key = int(value)
        elif kind == "decimal":
            key = declared.element.decode(str(value))
        else:
            key = float(value)
        buckets.append(Bucket(key, int(bucket["count"])))
    return FacetResult(facet.field, tuple(buckets))
