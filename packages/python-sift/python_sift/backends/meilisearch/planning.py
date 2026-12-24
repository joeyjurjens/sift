"""The queries a search becomes, sent together in multi-search requests."""

import math
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import boosts, facets
from python_sift.backends.hosted.numbers import Span
from python_sift.backends.hosted.text import finds_nothing, profile_parts
from python_sift.backends.meilisearch.compiler import (
    FilterCompiler,
    stopwords_as_listed,
    text_query,
)
from python_sift.backends.meilisearch.schema import vector_presence
from python_sift.backends.meilisearch.values import (
    ALL_FIELD,
    ID_FIELD,
    KEY_FIELD,
    Json,
    all_of,
    attribute,
    count_attribute,
    covered,
    covered_attribute,
    geo_field,
    literal,
    narrowed,
)
from python_sift.display import highlight
from python_sift.exceptions import ConfigurationError, UnsupportedFeature
from python_sift.query import ranking, syntax
from python_sift.query.facets import ConditionsFacet
from python_sift.query.nodes import (
    DocumentIds,
    FieldNode,
    Match,
    Nearest,
    NearestText,
    Node,
    Phrase,
    UserQuery,
    Within,
)
from python_sift.query.sorting import SCORE, by_score
from python_sift.schema.fields import ListField
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type SortKey = tuple[str, bool]
"""An attribute, and whether it's sorted descending."""
type Weight = tuple[str, float]
"""A filter, and what the scores of the documents that pass it are multiplied by."""

_OF_FEDERATION = ("page", "hitsPerPage", "offset", "limit", "distinct")
"""Parameters of the merged results, not of the queries they come from."""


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
    counted = (
        condition
        for facet in spec.facets
        if isinstance(facet, ConditionsFacet)
        for condition in facet.conditions
    )
    ranked = ranking.conditions(boosts.ordering(spec))
    for root in (*spec.filters, *counted, *ranked):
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


def weights(filters: FilterCompiler, spec: "SearchSpec") -> list[Weight]:
    """A filter for every factor the conditional boosts can add up to. Each
    document passes exactly one of them, so none is found or counted twice."""
    factors = boosts.factors(boosts.ordering(spec), filters.compile)
    if not factors:
        return []
    found: dict[float, list[str]] = {}
    for met, factor in boosts.combined(factors):
        only = all_of(
            clause if clause in met else f"NOT ({clause})" for clause in factors
        )
        assert only is not None
        # 2 x 3 and 6 are one weight, whatever the rounding.
        found.setdefault(float(f"{factor:.12g}"), []).append(only)
    return [
        (" OR ".join(f"({clause})" for clause in clauses), factor)
        for factor, clauses in found.items()
    ]


def federated(query: Json, weights: Sequence[Weight]) -> Json:
    """``query`` once for each weight, as a federated search: Meilisearch
    multiplies the scores and merges the hits, and cuts the page and counts
    the facets from all of them together."""
    federation = {name: query[name] for name in _OF_FEDERATION if name in query}
    if query.get("facets"):
        federation["facetsByIndex"] = {query["indexUid"]: query["facets"]}
    left_out = {*_OF_FEDERATION, "facets", "showRankingScore"}
    one = {name: value for name, value in query.items() if name not in left_out}
    return {
        "federation": federation,
        "queries": [
            {**narrowed(one, clause), "federationOptions": {"weight": weight}}
            for clause, weight in weights
        ],
    }


def _wordless(query: Node, stopwords: Collection[str]) -> bool:
    """Whether typed text leaves no word to score matches by. Meilisearch
    drops stopwords, but not a last word that can be the start of another."""

    def dropped(text: str) -> bool:
        listed = stopwords_as_listed(text, stopwords)
        return all(word in stopwords for word in WORD.findall(listed))

    if isinstance(query, UserQuery):
        parsed = syntax.parse(query.text)
        if query.prefix_last and parsed.ends_in_word:
            return False
        items = (item for group in parsed.groups for item in group)
        return all(dropped(word) for item in items for word in item.words)
    parts = profile_parts(query) or [query]
    return all(
        (isinstance(part, Phrase) or (isinstance(part, Match) and not part.prefix_last))
        and dropped(part.text)
        for part in parts
    )


def takes_turns(
    spec: "SearchSpec", alias: str, stopwords: Collection[str] = ()
) -> bool:
    """Whether a boosted search on an index whose ranking rules read a field
    has to be put together by ``Turns``. In groups or after another sort field
    that can't be done. What a visitor types never makes a search fail,
    though: typed text without words then has those rules before the boosts."""
    _, query = ranking.without_pins(spec.query)
    apart = spec.collapse is not None or any(item.field != SCORE for item in spec.sort)
    if query is not None and not ranking.unscored(query):
        return not apart and _wordless(query, stopwords)
    if apart:
        raise UnsupportedFeature(
            "boosting by a condition without text, in groups or after another "
            "sort field, on an index that ranks by a field",
            backend=alias,
            hint="Meilisearch puts the index's own ranking rules, such as a "
            "PopularityField's, first there. Search for text, or drop collapse() "
            "or order_by().",
        )
    return True


class Turns:
    """A boosted search without words on an index whose ranking rules read a
    field. There a federated search puts those rules before the weights. But
    every match scores 1, so the weights alone tell which hits come first:
    all those of the highest one, then the next, each in the index's order."""

    def __init__(self, query: Json, weights: Sequence[Weight]) -> None:
        self.weights = sorted(weights, key=lambda weight: -weight[1])
        size = query.get("hitsPerPage")
        if size is None:
            self.start, self.size = query["offset"], query["limit"]
        else:
            self.start, self.size = (query["page"] - 1) * size, size
        self.query = {
            name: value
            for name, value in query.items()
            if name not in ("page", "hitsPerPage")
        }

    def _of(self, turn: int, offset: int, limit: int) -> Json:
        clause, _ = self.weights[turn]
        query = {**self.query, "facets": [ALL_FIELD], "offset": offset, "limit": limit}
        return narrowed(query, clause)

    def first(self) -> list[Json]:
        """Counts every weight, with the hits of the first page, or those of
        a later one if it's still in the first turn."""
        return [
            self._of(
                turn,
                0 if turn else self.start,
                self.size if not turn or not self.start else 0,
            )
            for turn in range(len(self.weights))
        ]

    def then(self, responses: Sequence[Json]) -> list[Json]:
        """The queries for the hits of the page the first ones don't have."""
        self.hits: dict[int, list[Json]] = {}
        self.missing: list[int] = []
        queries = []
        passed = 0
        for turn, response in enumerate(responses):
            total = total_of({"totalHits": response["estimatedTotalHits"], **response})
            begin = max(0, self.start - passed)
            end = min(total, self.start + self.size - passed)
            passed += total
            if begin >= end:
                continue
            if not turn or not self.start:
                self.hits[turn] = response["hits"][: end - begin]
            else:
                self.missing.append(turn)
                queries.append(self._of(turn, begin, end - begin))
        return queries

    def finish(self, responses: Sequence[Json]) -> Json:
        for turn, response in zip(self.missing, responses, strict=True):
            self.hits[turn] = response["hits"]
        return {
            "hits": [
                {**hit, "_rankingScore": self.weights[turn][1]}
                for turn in sorted(self.hits)
                for hit in self.hits[turn]
            ]
        }


def merged(uid: str, response: Json) -> Json:
    """The response to a federated search in the form of any other."""
    found = (response.get("facetsByIndex") or {}).get(uid) or {}
    return {
        **response,
        "facetDistribution": found.get("distribution") or {},
        "facetStats": found.get("stats") or {},
        "hits": [
            {**hit, "_rankingScore": hit["_federation"]["weightedRankingScore"]}
            for hit in response["hits"]
        ],
    }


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
    pinned: PinnedPlan | None = None
    counts: Json | None = None
    """The total and facets, where the main query can't count them: on a
    cursor page (the cursor's filter only narrows the hits) and with pins
    (the main query leaves the pinned documents out)."""
    facets: dict[str, Json] = field(default_factory=dict)
    cursor_keys: list[SortKey] = field(default_factory=list)
    weights: list[Weight] = field(default_factory=list)
    """What boosts multiply the scores of the main query's hits by."""
    in_turn: bool = False
    """Whether the hits of each weight follow those of a higher one."""

    def queries(self) -> list[Json]:
        counts = [self.counts] if self.counts is not None else []
        return [self.main, *counts, *self.facets.values()]

    def sent(self) -> list[Json]:
        """``queries()`` as Meilisearch takes them: a boosted main query is a
        federated search."""
        main, *others = self.queries()
        if self.in_turn:
            return [*Turns(main, self.weights).first(), *others]
        return [federated(main, self.weights) if self.weights else main, *others]

    def counting(self) -> Json:
        return {
            **self.common,
            "filter": self.narrowed,
            "facets": [ALL_FIELD],
            "page": 1,
            "hitsPerPage": 0,
        }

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
    ranks_by_field: bool = False,
    stopwords: Collection[str] = (),
) -> Plan:
    """``elements`` is what ``most_elements`` found, for ``match()`` filters.
    ``ranks_by_field`` says whether the index's ranking rules read fields, and
    ``stopwords`` which words Meilisearch leaves out."""
    filters = FilterCompiler(index, alias, elements)
    text = text_query(index, spec.query, alias)
    if text.k is None:
        text = replace(text, q=stopwords_as_listed(text.q, stopwords))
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
        "showRankingScore": text.q != ""
        or text.k is not None
        or bool(boosts.ordering(spec)),
    }
    if spec.collapse is not None:
        main["distinct"] = attribute(index, spec.collapse)
    result = Plan(
        main, common=common, narrowed=narrowed, weights=weights(filters, spec)
    )
    keys = sort_for(index, spec, alias)
    ranked = by_score(spec) and (
        not spec.sort or any(item.field == SCORE for item in spec.sort)
    )
    if not ranked:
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
    if keys and not ranked and not by_distance and not text.pinned:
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
    if result.weights and ranks_by_field and takes_turns(spec, alias, stopwords):
        result.in_turn = True
        result.counts = result.counting()
    elif spec.collapse is not None and result.weights:
        # A federated search counts a group once for each weight in it.
        result.counts = {
            **common,
            "filter": narrowed,
            "distinct": main["distinct"],
            "page": 1,
            "hitsPerPage": 0,
        }
    plain, separate = facets.split_terms(spec)
    for facet in separate:
        result.facets[facet.field] = {
            **result.counting(),
            "filter": all_of([*base, *facets.narrowing(chosen, facet)]),
            "facets": [facet.field],
        }
    plain_facets = [ALL_FIELD, *(facet.field for facet in plain)]
    start = (spec.page - 1) * spec.page_size
    if text.k is not None:
        # Only the k nearest count, so page within them.
        main.update(offset=start, limit=max(0, min(spec.page_size, text.k - start)))
        main["facets"] = plain_facets
        return result
    if not text.pinned:
        main.update(page=spec.page, hitsPerPage=spec.page_size)
        if spec.collapse is None or not result.weights:
            counting = result.counts if result.counts is not None else main
            counting["facets"] = plain_facets
        return result
    pinned_filter = filters.compile(DocumentIds(text.pinned))
    chosen_fields = {} if retrieved is None else {"attributesToRetrieve": retrieved}
    result.pinned = PinnedPlan(
        fetch={
            "indexUid": uid,
            "q": "",
            "filter": all_of([narrowed, pinned_filter]),
            "page": 1,
            "hitsPerPage": len(text.pinned),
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
    result.counts["facets"] = plain_facets
    # The window is shifted by after_pins(), once we know how many pins passed.
    main.update(
        filter=all_of([narrowed, f"NOT ({pinned_filter})"]),
        offset=start,
        limit=spec.page_size,
    )
    return result


def total_of(response: Json) -> int:
    """The exact total: ``totalHits`` stops at ``maxTotalHits``, the count of
    a value every document has doesn't. Documents written before they had it
    leave that count short."""
    every = (response.get("facetDistribution") or {}).get(ALL_FIELD) or {}
    return max(every.get("true", 0), response.get("totalHits", 0))


class RangeCounting:
    """Numeric facets on Meilisearch: bounds from ``facetStats``, and one
    counting query per bucket or range."""

    def __init__(
        self, index: type["Index"], search_plan: Plan, filters: FilterCompiler
    ) -> None:
        self.index = index
        self.source = search_plan.counting()
        self.filters = filters

    def condition_queries(self, conditions: Sequence[Node]) -> list[Json]:
        return [
            narrowed(self.source, self.filters.compile(condition))
            for condition in conditions
        ]

    def total(self, response: Json) -> int:
        return total_of(response)

    def stats_query(self, field: str) -> Json:
        return {**self.source, "facets": [attribute(self.index, field)]}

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
            queries.append(narrowed(self.source, bounded))
        return queries

    def counts(
        self, field: str, spans: Sequence[Span], responses: Sequence[Json]
    ) -> list[int]:
        return [total_of(response) for response in responses]
