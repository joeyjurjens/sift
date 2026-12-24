"""Meilisearch's multi-search responses as sift results."""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from python_sift.backends.base.vectors import find_nearest
from python_sift.backends.hosted import facets
from python_sift.backends.meilisearch.planning import Plan, SortKey
from python_sift.backends.meilisearch.values import ID_FIELD, Json
from python_sift.display import highlight
from python_sift.query.facets import TermsFacet
from python_sift.query.nodes import NearestText
from python_sift.results import FacetResult, FacetResults, Hit, Results
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def parse_results[I: "Index"](
    index: type[I],
    spec: "SearchSpec",
    search_plan: Plan,
    responses: Sequence[Json],
    *,
    pinned: Sequence[Json] = (),
    numeric: dict[str, FacetResult],
    max_total_hits: int,
    selected_counts: dict[str, dict[str, int]] | None = None,
    hybrid_window: bool = False,
) -> "Results[I]":
    """``responses`` answer ``search_plan.queries()``; ``pinned`` the pinned
    plan's fetch and matching queries, when there is one."""
    main, *rest = responses
    raws = main["hits"]
    if hybrid_window:
        start = (spec.page - 1) * spec.page_size
        raws = raws[start : start + spec.page_size]
    hits = [hit(index, spec, raw, keys=search_plan.cursor_keys) for raw in raws]
    distribution = dict(main.get("facetDistribution") or {})
    if search_plan.counts is not None:
        counts, *facet_responses = rest
        total = counts["totalHits"]
        distribution.update(counts.get("facetDistribution") or {})
    else:
        facet_responses = rest
        nearest = find_nearest(spec.query) or (
            spec.query if isinstance(spec.query, NearestText) else None
        )
        total = (
            min(nearest.k, main["estimatedTotalHits"])
            if nearest is not None
            else main["totalHits"]
        )
    if search_plan.pinned is not None:
        fetched, matching = pinned
        order = {doc_id: n for n, doc_id in enumerate(search_plan.pinned.ids)}
        pinned_hits = sorted(
            (hit(index, spec, raw, pinned=True) for raw in fetched["hits"]),
            key=lambda found: order.get(found.id, len(order)),
        )
        start = (spec.page - 1) * spec.page_size
        hits = pinned_hits[start : start + spec.page_size] + hits
        total += len(fetched["hits"]) - matching["totalHits"]
    for name, response in zip(search_plan.facets, facet_responses, strict=True):
        distribution[name] = (response.get("facetDistribution") or {}).get(name, {})
    distribution.update(selected_counts or {})
    found: dict[str, FacetResult] = {}
    for facet in spec.facets:
        if isinstance(facet, TermsFacet):
            found[facet.field] = facets.terms_result(
                index.get_field(facet.field),
                facet,
                distribution.get(facet.field, {}),
            )
        elif facet.field in numeric:
            found[facet.field] = numeric[facet.field]
    everything = [*pinned, *responses]
    return Results(
        index=index,
        spec=spec,
        hits=tuple(hits),
        total=total,
        total_is_exact=total < max_total_hits,
        facets=FacetResults(found),
        raw=everything if len(everything) > 1 else main,
    )


def hit[I: "Index"](
    index: type[I],
    spec: "SearchSpec",
    raw: Json,
    *,
    pinned: bool = False,
    keys: Sequence[SortKey] = (),
) -> Hit[I]:
    data = {name: raw.get(name) for name in index.get_fields()}
    doc_id = str(raw[ID_FIELD])
    formatted = raw.get("_formatted") or {}
    highlights = {}
    typed = highlight.Typed.of(spec.query)
    for name in spec.highlight:
        value = formatted.get(name)
        fragments = value if isinstance(value, list) else [value]
        marked = tuple(
            part
            for fragment in fragments
            if isinstance(fragment, str) and highlight.has_match(fragment)
            for part in highlight.fragments(fragment, spec.snippets, typed)
        )
        if marked:
            highlights[name] = marked
    return Hit(
        id=doc_id,
        doc=index.from_document(Document(doc_id, index.from_json(data))),
        score=None if pinned or spec.query is None else raw.get("_rankingScore"),
        highlights=highlights,
        sort_key=tuple(raw.get(name) for name, _ in keys) if keys else None,
    )


def matched_texts(raw: Json) -> list[str]:
    """The text a hit matched, from ``_matchesPosition`` (byte offsets)."""
    texts = []
    for name, positions in (raw.get("_matchesPosition") or {}).items():
        value = raw.get(name.split(".")[0])
        for text in value if isinstance(value, list) else [value]:
            if not isinstance(text, str):
                continue
            encoded = text.encode()
            for position in positions:
                start, length = position["start"], position["length"]
                texts.append(encoded[start : start + length].decode(errors="ignore"))
    return texts
