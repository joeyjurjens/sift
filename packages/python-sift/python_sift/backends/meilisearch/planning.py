"""The queries a search becomes, sent together in multi-search requests."""

import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import facets
from python_sift.backends.hosted.numbers import Span
from python_sift.backends.hosted.text import finds_nothing
from python_sift.backends.meilisearch.compiler import FilterCompiler, text_query
from python_sift.backends.meilisearch.schema import vector_presence
from python_sift.backends.meilisearch.values import (
    ID_FIELD,
    KEY_FIELD,
    MAX_FILTER_BYTES,
    Json,
    all_of,
    attribute,
    count_attribute,
    covered,
    covered_attribute,
    geo_field,
    literal,
)
from python_sift.display import highlight
from python_sift.exceptions import ConfigurationError, UnsupportedFeature
from python_sift.query.nodes import DocumentIds, FieldNode, Nearest, NearestText, Within
from python_sift.query.sorting import SCORE
from python_sift.schema.fields import ListField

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


def matched_fields(spec: "SearchSpec") -> dict[str, set[str]]:
    """The sub-fields the search's ``match()`` filters read, per nested field."""
    found: dict[str, set[str]] = {}
    for root in spec.filters:
        for node in root.walk():
            if isinstance(node, Within):
                found.setdefault(node.path, set()).update(
                    part.field.removeprefix(f"{node.path}.")
                    for part in node.child.walk()
                    if isinstance(part, FieldNode)
                )
    return found


def uncovered_query(uid: str, fields: Mapping[str, Iterable[str]]) -> Json:
    """Counts the documents without positions for all of ``fields``, the
    sub-fields per nested field."""
    present = all_of(
        f"{covered_attribute(path)} = {literal(covered(name))}"
        for path, names in sorted(fields.items())
        for name in sorted(names)
    )
    return {
        "indexUid": uid,
        "q": "",
        "filter": f"NOT ({present})",
        "page": 1,
        "hitsPerPage": 0,
    }


def check_covered(uid: str, fields: Iterable[str], response: Json) -> None:
    if response["totalHits"]:
        raise ConfigurationError(
            f"{uid} holds documents stored without what match() needs on "
            f"{', '.join(sorted(fields))}; rebuild it (sift rebuild)."
        )


def elements_queries(uid: str, fields: Mapping[str, Iterable[str]]) -> list[Json]:
    """Asks how many elements each nested field has at most
    (``most_elements``), and whether every document has positions for them.

    ``match()`` filters each position there is, and a position past the last
    one it knows of would be missed without a word, so this is asked with
    every search rather than remembered.
    """
    counts = {
        "indexUid": uid,
        "q": "",
        "facets": [count_attribute(path) for path in sorted(fields)],
        "page": 1,
        "hitsPerPage": 0,
    }
    return [counts, uncovered_query(uid, fields)]


def most_elements(paths: Iterable[str], response: Json) -> dict[str, int]:
    stats = response.get("facetStats") or {}
    return {
        path: int(stats[name]["max"]) if (name := count_attribute(path)) in stats else 0
        for path in paths
    }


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
    hybrid_window: int | None = None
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
        """Hybrid ranking decides whether to include semantic hits from the
        requested depth. Even count-only searches need the full window."""
        query = {**self.common, "filter": self.narrowed, "page": 1, "hitsPerPage": 0}
        if self.hybrid_window is not None:
            query.update(
                hitsPerPage=self.hybrid_window, attributesToRetrieve=[ID_FIELD]
            )
        return query

    def after_pins(self, spec: "SearchSpec", pinned: int) -> None:
        """Shift the main query's window past the ``pinned`` documents found,
        which fill the first slots."""
        start = (spec.page - 1) * spec.page_size
        self.main.update(
            offset=max(0, start - pinned),
            limit=max(0, spec.page_size - max(0, pinned - start)),
        )


def _retrieved(index: type["Index"], spec: "SearchSpec") -> list[str] | None:
    """The attributes hits come with; ``None`` for all of them."""
    fields = spec.fields
    if fields is None:
        if not index.nested_fields():
            return None
        # Elements are stored a second time for match(); leave that copy out.
        fields = tuple(index.get_fields())
    # Sort fields too: cursors are built from the last hit's values.
    sorted_by = [
        attribute(index, item.field)
        for item in spec.sort
        if item.field != SCORE and item.origin is None
    ]
    return list(dict.fromkeys([*fields, *sorted_by, ID_FIELD, KEY_FIELD]))


def plan(
    index: type["Index"],
    spec: "SearchSpec",
    uid: str,
    alias: str,
    elements: Mapping[str, int] | None = None,
    *,
    hybrid_window: int | None = None,
) -> Plan:
    """``elements`` is what ``most_elements`` found, for ``match()`` filters."""
    filters = FilterCompiler(index, alias, elements)
    text = text_query(index, spec.query, alias)
    base = [filters.compile(node) for node in spec.filters]
    if (
        isinstance(spec.query, Nearest | NearestText)
        and index.get_field(spec.query.field).null
    ):
        base.append(f"{vector_presence(spec.query.field)} = true")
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
    result = Plan(main, common=common, narrowed=narrowed, hybrid_window=hybrid_window)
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
    retrieved = _retrieved(index, spec)
    if retrieved is not None:
        main["attributesToRetrieve"] = retrieved
    if spec.highlight:
        main["attributesToHighlight"] = list(spec.highlight)
        main["highlightPreTag"] = highlight.START
        main["highlightPostTag"] = highlight.END
    plain, separate = facets.split_terms(spec)
    for facet in separate:
        result.facets[facet.field] = {
            **result.counting(),
            "filter": all_of([*base, *facets.narrowing(chosen, facet)]),
            "facets": [facet.field],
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
        if hybrid_window is not None:
            main.update(page=1, hitsPerPage=hybrid_window)
        else:
            main.update(page=spec.page, hitsPerPage=spec.page_size)
        if plain_facets:
            (result.counts if result.counts is not None else main)["facets"] = (
                plain_facets
            )
        return result
    pinned_filter = filters.compile(DocumentIds(text.pinned))
    chosen_fields = {} if retrieved is None else {"attributesToRetrieve": retrieved}
    result.pinned = PinnedPlan(
        fetch={
            "indexUid": uid,
            "q": "",
            "filter": all_of([narrowed, pinned_filter]),
            "limit": len(text.pinned),
            **chosen_fields,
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

    def __init__(
        self, index: type["Index"], search_plan: Plan, *, backend: str
    ) -> None:
        self.index = index
        self.source = search_plan.counting()
        self.backend = backend
        self.hybrid_limit = search_plan.hybrid_window
        self.bucket_limit: int | None = None

    def among(self, ids: tuple[str, ...]) -> None:
        # A native hook can change which documents match in ways we can't
        # reproduce in a bucket query. Count just the ids it actually returned.
        clause = FilterCompiler(self.index, self.backend).compile(DocumentIds(ids))
        if len(clause.encode()) > MAX_FILTER_BYTES:
            raise UnsupportedFeature(
                "counting numeric facets over this many hybrid result ids",
                backend=self.backend,
                hint="Narrow the search or use shorter document ids.",
            )
        self.source = {
            "indexUid": self.source["indexUid"],
            "q": "",
            "filter": clause,
            "page": 1,
            "hitsPerPage": 0,
        }
        self.hybrid_limit = None

    def check_hybrid(self, response: Json, *, bucket: bool = False) -> None:
        if self.hybrid_limit is None:
            return
        # The semantic candidates cover the filtered documents, even outside
        # the page. A full page of good keyword hits can skip that search;
        # adding a bucket filter could then bring semantic matches back.
        capped = response["totalHits"] >= self.hybrid_limit
        if bucket and capped:
            raise UnsupportedFeature(
                "a capped hybrid facet bucket",
                backend=self.backend,
                hint="Increase max_total_hits and run sift setup, or use narrower buckets.",
            )
        if self.source["hybrid"]["semanticRatio"] == 0:
            return
        # When the engine embeds the text, a failed embedding can silently
        # fall back to keyword-only results even below the limit.
        unconfirmed = "vector" not in self.source and not response.get("queryVector")
        if not response.get("semanticHitCount") and (capped or unconfirmed):
            raise UnsupportedFeature(
                "numeric facets when Meilisearch may have skipped semantic search",
                backend=self.backend,
                hint="Check the embedder, raise max_total_hits and run sift setup, or narrow the search.",
            )

    def stats_query(self, field: str) -> Json:
        return {**self.source, "facets": [attribute(self.index, field)]}

    def bounds(self, field: str, response: Json) -> tuple[Any, Any] | None:
        self.check_hybrid(response)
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
            if (
                span.lower is not None
                and span.upper is not None
                and isinstance(self.index.get_field(field), ListField)
            ):
                # Two comparisons can match different elements. TO checks one
                # stored double and includes its upper bound.
                last = math.nextafter(span.upper, -math.inf)
                bounded = f"{name} {literal(span.lower)} TO {literal(last)}"
            else:
                # EXISTS also accepts nulls and empty lists.
                bounded = (
                    " AND ".join(parts) or f"{name} >= {literal(-sys.float_info.max)}"
                )
            queries.append(
                {
                    **self.source,
                    "filter": all_of([self.source["filter"], bounded]),
                }
            )
        return queries

    def counts(
        self, field: str, spans: Sequence[Span], responses: Sequence[Json]
    ) -> list[int]:
        for response in responses:
            self.check_hybrid(response, bucket=True)
            if (
                self.bucket_limit is not None
                and response["totalHits"] >= self.bucket_limit
            ):
                raise UnsupportedFeature(
                    "a capped numeric facet bucket",
                    backend=self.backend,
                    hint="Increase max_total_hits and run sift setup, or use narrower buckets.",
                )
        return [response["totalHits"] for response in responses]
