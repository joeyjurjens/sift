"""The queries a search becomes, sent together in multi-search requests."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import facets
from python_sift.backends.hosted.numbers import Span
from python_sift.backends.hosted.text import finds_nothing
from python_sift.backends.meilisearch.compiler import FilterCompiler, text_query
from python_sift.backends.meilisearch.values import (
    ID_FIELD,
    KEY_FIELD,
    Json,
    all_of,
    attribute,
    geo_field,
    literal,
)
from python_sift.display import highlight
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import DocumentIds
from python_sift.query.sorting import SCORE

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type SortKey = tuple[str, bool]
"""An attribute, and whether it's sorted descending."""


def sort_for(index: type["Index"], spec: "SearchSpec", alias: str) -> list[SortKey]:
    items = list(spec.sort)
    if items and items[-1].field == SCORE:
        if items[-1].descending is False:
            raise UnsupportedFeature("sorting by ascending relevance", backend=alias)
        # Relevance is what Meilisearch falls back to after the sort rule.
        items.pop()
    if any(item.field == SCORE for item in items):
        raise UnsupportedFeature(
            "relevance before other sort fields",
            backend=alias,
            hint="Meilisearch sorts by fields first, then relevance.",
        )
    keys = []
    for item in items:
        if item.origin is None:
            keys.append((attribute(index, item.field), item.descending))
            continue
        if item.field != geo_field(index):
            raise UnsupportedFeature(
                f"sorting by distance on {item.field!r}",
                backend=alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )
        lat, lon = item.origin
        keys.append((f"_geoPoint({lat!r}, {lon!r})", item.descending))
    return keys


def sort_param(keys: Sequence[SortKey]) -> list[str]:
    return [f"{name}:{'desc' if descending else 'asc'}" for name, descending in keys]


def keyset(keys: Sequence[SortKey], values: Sequence[Any]) -> str:
    """Documents after ``values`` in the ``keys`` order (cursor pagination).

    Missing values sort last in Meilisearch, in either direction.
    """

    def missing(name: str) -> str:
        return f"({name} NOT EXISTS OR {name} IS NULL)"

    clauses = []
    for position, ((name, descending), value) in enumerate(
        zip(keys, values, strict=True)
    ):
        if value is None:
            continue  # nothing comes after a missing value but more missing ones
        equal = [
            missing(n) if v is None else f"{n} = {literal(v)}"
            for (n, _), v in zip(keys[:position], values[:position], strict=True)
        ]
        later = (
            f"({name} {'<' if descending else '>'} {literal(value)} OR {missing(name)})"
        )
        clauses.append(" AND ".join([*equal, later]))
    return " OR ".join(f"({clause})" for clause in clauses) or f"{KEY_FIELD} NOT EXISTS"


@dataclass(frozen=True)
class PinnedPlan:
    """Extra queries for pinned ids, sent before the others.

    ``fetch`` gets the pinned documents that pass the filters, and
    ``matching`` counts those the text matches too, so pinned documents are
    merged in front without being counted twice.
    """

    fetch: Json
    matching: Json
    ids: tuple[str, ...]


@dataclass
class Plan:
    """The queries one search needs, sent together as a multi-search.

    ``main`` returns the hits; ``facets`` holds one query per terms facet
    that can't be counted by the main query (``hosted.facets.split_terms``).
    """

    main: Json
    common: Json
    """The query string and its parameters, for follow-up queries."""
    narrowed: str | None
    """Filters plus facet selections, for follow-up queries."""
    pinned: PinnedPlan | None = None
    counts: Json | None = None
    """The total and facets, where the main query can't count them: on a
    cursor page (the cursor's filter only narrows the hits) and with pins
    (the main query leaves the pinned documents out)."""
    facets: dict[str, Json] = field(default_factory=dict)
    cursor_keys: list[SortKey] = field(default_factory=list)

    def queries(self) -> list[Json]:
        counts = [self.counts] if self.counts is not None else []
        return [self.main, *counts, *self.facets.values()]

    def counting(self) -> Json:
        """A query counting the matches, without hits."""
        return {**self.common, "filter": self.narrowed, "page": 1, "hitsPerPage": 0}

    def after_pins(self, spec: "SearchSpec", pinned: int) -> None:
        """Shift the main query's window past the ``pinned`` documents found,
        which fill the first slots."""
        start = (spec.page - 1) * spec.page_size
        self.main.update(
            offset=max(0, start - pinned),
            limit=max(0, spec.page_size - max(0, pinned - start)),
        )


def plan(index: type["Index"], spec: "SearchSpec", uid: str, alias: str) -> Plan:
    filters = FilterCompiler(index, alias)
    text = text_query(index, spec.query, alias)
    base = [filters.compile(node) for node in spec.filters]
    if finds_nothing(spec.query):
        base.append(f"{KEY_FIELD} NOT EXISTS")
    chosen = facets.selections(spec, filters.compile)
    narrowed = all_of([*base, *chosen.values()])
    common: Json = {"indexUid": uid, "q": text.q, **text.params}
    main: Json = {
        **common,
        "filter": narrowed,
        "showRankingScore": text.q != "" or text.k is not None,
    }
    if spec.collapse is not None:
        main["distinct"] = attribute(index, spec.collapse)
    result = Plan(main, common=common, narrowed=narrowed)
    keys = sort_for(index, spec, alias)
    if keys or spec.query is None:
        # A total order, for cursors; by relevance there is none.
        keys.append((KEY_FIELD, False))
    by_distance = any(item.origin is not None for item in spec.sort)
    if by_distance and spec.after is not None:
        raise UnsupportedFeature(
            "cursors over a distance sort",
            backend=alias,
            hint="Meilisearch can't filter on distance; page by number instead.",
        )
    if text.k is not None and spec.sort:
        raise UnsupportedFeature(
            "sorting the nearest vectors",
            backend=alias,
            hint="Meilisearch would sort before taking the k nearest; drop order_by().",
        )
    if text.pinned and spec.after is not None:
        raise UnsupportedFeature(
            "cursors with pinned documents",
            backend=alias,
            hint="Pinned documents lead the first page; page by number instead.",
        )
    if keys:
        main["sort"] = sort_param(keys)
    if keys and not by_distance and not text.pinned:
        result.cursor_keys = keys
        if spec.after is not None:
            main["filter"] = all_of([narrowed, keyset(keys, spec.after)])
            result.counts = result.counting()
    if spec.fields is not None:
        # Sort fields too: cursors are built from the last hit's values.
        sorted_by = [
            attribute(index, item.field)
            for item in spec.sort
            if item.field != SCORE and item.origin is None
        ]
        main["attributesToRetrieve"] = list(
            dict.fromkeys([*spec.fields, *sorted_by, ID_FIELD, KEY_FIELD])
        )
    if spec.highlight:
        main["attributesToHighlight"] = list(spec.highlight)
        main["highlightPreTag"] = highlight.START
        main["highlightPostTag"] = highlight.END
    plain, separate = facets.split_terms(spec)
    for facet in separate:
        result.facets[facet.field] = {
            **common,
            "filter": all_of([*base, *facets.narrowing(chosen, facet)]),
            "facets": [facet.field],
            "page": 1,
            "hitsPerPage": 0,
        }
    plain_facets = [facet.field for facet in plain]
    start = (spec.page - 1) * spec.page_size
    if text.k is not None:
        # Only the k nearest count, so page within them.
        main.update(offset=start, limit=max(0, min(spec.page_size, text.k - start)))
        if plain_facets:
            main["facets"] = plain_facets
        return result
    if not text.pinned:
        main.update(page=spec.page, hitsPerPage=spec.page_size)
        if plain_facets:
            (result.counts if result.counts is not None else main)["facets"] = (
                plain_facets
            )
        return result
    pinned_filter = filters.compile(DocumentIds(text.pinned))
    result.pinned = PinnedPlan(
        fetch={
            "indexUid": uid,
            "q": "",
            "filter": all_of([narrowed, pinned_filter]),
            "limit": len(text.pinned),
        },
        matching={
            **common,
            "filter": all_of([narrowed, pinned_filter]),
            "page": 1,
            "hitsPerPage": 0,
        },
        ids=text.pinned,
    )
    result.counts = result.counting()
    if plain_facets:
        result.counts["facets"] = plain_facets
    # The window is shifted by after_pins(), once we know how many pins passed.
    main.update(
        filter=all_of([narrowed, f"NOT ({pinned_filter})"]),
        offset=start,
        limit=spec.page_size,
    )
    return result


class RangeCounting:
    """Numeric facets on Meilisearch: bounds from ``facetStats``, and one
    counting query per bucket or range."""

    def __init__(self, index: type["Index"], search_plan: Plan) -> None:
        self.index = index
        self.plan = search_plan

    def stats_query(self, field: str) -> Json:
        return {**self.plan.counting(), "facets": [attribute(self.index, field)]}

    def bounds(self, field: str, response: Json) -> tuple[Any, Any] | None:
        found = (response.get("facetStats") or {}).get(attribute(self.index, field))
        return None if found is None else (found["min"], found["max"])

    def count_queries(self, field: str, spans: Sequence[Span]) -> list[Json]:
        name = attribute(self.index, field)
        queries = []
        for span in spans:
            parts = [
                *(
                    [f"{name} >= {literal(span.lower)}"]
                    if span.lower is not None
                    else []
                ),
                *(
                    [f"{name} < {literal(span.upper)}"]
                    if span.upper is not None
                    else []
                ),
            ]
            bounded = " AND ".join(parts) or f"{name} EXISTS"
            queries.append(
                {
                    **self.plan.counting(),
                    "filter": all_of([self.plan.narrowed, bounded]),
                }
            )
        return queries

    def counts(
        self, field: str, spans: Sequence[Span], responses: Sequence[Json]
    ) -> list[int]:
        return [response["totalHits"] for response in responses]
