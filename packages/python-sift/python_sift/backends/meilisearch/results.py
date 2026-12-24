"""Meilisearch's multi-search responses as sift results."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.vectors import find_nearest
from python_sift.backends.hosted import facets
from python_sift.backends.hosted.numbers import facet_value
from python_sift.backends.meilisearch.planning import Plan, SortKey
from python_sift.backends.meilisearch.values import ID_FIELD, Json, facet_key
from python_sift.display import highlight
from python_sift.query.facets import TermsFacet
from python_sift.query.nodes import NearestText
from python_sift.results import FacetResult, FacetResults, Hit, Results
from python_sift.schema.hierarchy import HierarchyField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def window_page[I: "Index"](found: Results[I], spec: "SearchSpec") -> Results[I]:
    """Collapse and page a complete ranking in its final order."""
    hits = found.hits
    if spec.collapse:
        groups = {}
        for item in hits:
            value = facet_key(item.doc._data.get(spec.collapse))
            groups.setdefault((value, item.id if value is None else None), item)
        hits = tuple(groups.values())
    start = (spec.page - 1) * spec.page_size
    return replace(
        found,
        spec=spec,
        hits=hits[start : start + spec.page_size],
        total=len(hits),
        total_is_exact=True,
    )


@dataclass(frozen=True)
class MissingSelection:
    field: str
    missing: set[Any]
    counts: dict[str, int]
    source: Json
    response: Json


def missing_selections(
    index: type["Index"],
    spec: "SearchSpec",
    search_plan: Plan,
    responses: Sequence[Json],
) -> list[MissingSelection]:
    """Selected values not in the distribution, possibly past its limit."""
    found = []
    queries = search_plan.queries()
    for facet in spec.facets:
        if not isinstance(facet, TermsFacet) or not facet.selected:
            continue
        source = search_plan.facets.get(
            facet.field, search_plan.counts or search_plan.main
        )
        response = responses[queries.index(source)]
        counts = (response.get("facetDistribution") or {}).get(facet.field, {})
        inner = index.get_field(facet.field).element
        known = {facet_key(facet_value(inner, key)) for key in counts}
        missing = {value for value in facet.selected if facet_key(value) not in known}
        if missing:
            found.append(
                MissingSelection(facet.field, missing, counts, source, response)
            )
    return found


def _selected_spellings(facet: TermsFacet, counts: dict[str, int]) -> dict[str, int]:
    # Keep the checkbox spelling, not a second bucket for the spelling the
    # engine happened to return. Each spelling selects the same documents.
    spellings: dict[str, list[str]] = {}
    for value in facet.selected:
        if isinstance(value, str):
            spellings.setdefault(facet_key(value), []).append(value)
    if not spellings:
        return counts
    return {
        spelling: count
        for key, count in counts.items()
        for spelling in spellings.get(facet_key(key), [key])
    }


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
    facet_limit: int | None = None,
) -> "Results[I]":
    """``responses`` answer ``search_plan.queries()``; ``pinned`` the pinned
    plan's fetch and matching queries, when there is one."""
    main, *rest = responses
    raws = main["hits"]
    if search_plan.hybrid_window is not None:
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
            declared = index.get_field(facet.field)
            counted = facets.terms_result(
                declared,
                facet,
                _selected_spellings(facet, distribution.get(facet.field, {})),
            )
            # A cached tree needs the limit in force when its counts were collected.
            if isinstance(declared, HierarchyField):
                counted = replace(counted, bucket_limit=facet_limit)
            found[facet.field] = counted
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
