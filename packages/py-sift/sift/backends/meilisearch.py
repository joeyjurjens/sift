"""Meilisearch backend (``pip install django-sift[meilisearch]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {
                "url": "http://localhost:7700",
                "api_key": "...",
                "index_prefix": "myproject_",
                "max_total_hits": 1000,      # how deep paging can go
                "max_values_per_facet": 100,
                "index_settings": {"typoTolerance": {"enabled": True}},
                "task_timeout": 30,          # seconds wait() blocks per write
            },
        },
    }

How sift maps onto Meilisearch:

- Field boosts become the order of ``searchableAttributes``: Meilisearch ranks
  by attribute order, not by numeric weights.
- ``sort`` is moved to the front of the ranking rules, so an explicit
  ``order_by()`` wins over relevance, as on the other backends.
- Dates, datetimes and decimals are also stored as numbers in hidden
  ``sift_n_<field>`` attributes, which filters and sorting use; the first geo
  field is stored as ``_geo``.
- Meilisearch has one query string per search, so text queries must be a
  single ``Match``/``Phrase``/``Fuzzy``/``Autocomplete`` (optionally
  ``Pinned``); ``And``/``Or`` of text raises ``UnsupportedFeature``. Every
  word is typo-tolerant, so ``Fuzzy`` is a plain query here.
- Pinned results and disjunctive facets are emulated with extra queries, sent
  together in one multi-search request.
- Writes are tasks: ``WriteResult.wait()`` waits for the task and raises if
  it failed. Document ids may only contain ``a-z A-Z 0-9 - _``.
- Rebuilds fill a staging index and swap it in atomically.

``Search.native()`` hooks receive the main query's parameters (a dict) and
return a modified copy. ``backend.client`` is the native client.
"""

import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import meilisearch
from meilisearch.errors import MeilisearchApiError

from sift.backends.base import highlight
from sift.backends.base.base import (
    BaseBackend,
    Issue,
    Level,
    Rebuild,
    WriteResult,
)
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.facet_values import TEXT_TYPES, value_matches
from sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    WriteVisibility,
)
from sift.backends.base.vectors import find_nearest
from sift.backends.hosted import (
    NUMBER_PREFIX,
    NUMERIC_SHADOW,
    element,
    facet_value,
    from_number,
    histogram_buckets,
    number,
    numbers,
    stored_number,
)
from sift.exceptions import SiftError, UnsupportedFeature
from sift.query import spelling, stopwords, synonyms, syntax
from sift.query.facets import HistogramFacet, RangeFacet, StatsFacet, TermsFacet
from sift.query.nodes import (
    And,
    AnyOf,
    Autocomplete,
    Compare,
    Comparison,
    DocumentIds,
    Everything,
    Exists,
    FieldBoost,
    Fuzzy,
    GeoBox,
    GeoDistance,
    GeoPolygon,
    Hybrid,
    Match,
    Nearest,
    NearestText,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Range,
    Similarity,
    StartsWith,
    TextNode,
    UserQuery,
)
from sift.query.sorting import SCORE
from sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from sift.schema.fields import GeoPointField, VectorField
from sift.schema.index import Document
from sift.text import languages

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Json = dict[str, Any]

ID_FIELD = "sift_id"
GEO_FIELD = "_geo"
GEOJSON_FIELD = "_geojson"
_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{1,511}$")
_INVALID_NAME = re.compile(r"[^A-Za-z0-9_-]")
_COMPARISONS = {
    Comparison.GT: ">",
    Comparison.GTE: ">=",
    Comparison.LT: "<",
    Comparison.LTE: "<=",
}


class TaskFailed(SiftError):
    pass


def geo_field(index: type["Index"]) -> str | None:
    """The field stored as ``_geo``; Meilisearch has one geo point per document."""
    return next(
        (
            name
            for name, f in index.get_fields().items()
            if isinstance(f, GeoPointField)
        ),
        None,
    )


def attribute(index: type["Index"], name: str) -> str:
    """The attribute filters and sorting use for a field."""
    if element(index.get_field(name)).type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def to_meili(index: type["Index"], doc: Document) -> Json:
    if not _VALID_ID.match(doc.id):
        raise ValueError(
            f"Meilisearch ids may only contain a-z, A-Z, 0-9, - and _ (up to 511 "
            f"characters); {doc.id!r} doesn't. Override get_document_id()."
        )
    body = {**index.to_json(doc.data), ID_FIELD: doc.id}
    for name, declared in index.get_fields().items():
        if element(declared).type_name in NUMERIC_SHADOW:
            body[NUMBER_PREFIX + name] = numbers(declared, doc.data.get(name))
    geo = geo_field(index)
    if geo is not None:
        point = doc.data.get(geo)
        body[GEO_FIELD] = (
            None if point is None else {"lat": point.lat, "lng": point.lon}
        )
        if point is not None:
            # Polygon filters (_geoPolygon) read GeoJSON, not _geo; unlike
            # _geo it can't be null, so documents without a point omit it.
            body[GEOJSON_FIELD] = {
                "type": "Point",
                "coordinates": [point.lon, point.lat],
            }
    vector_fields = vectors_of(index)
    if vector_fields:
        vectors: Json = {}
        for name in vector_fields:
            value = doc.data.get(name)
            if name not in engine_embedded(index):
                vectors[embedder(name)] = None if value is None else list(value)
                continue
            # The engine's vectors stay in Meilisearch; the document keeps no copy.
            body.pop(name, None)
            if isinstance(value, str):
                # Meilisearch embeds this text, through the documentTemplate.
                body[text_attribute(name)] = value
            elif value is not None:
                # A vector from the application: kept, not re-embedded.
                vectors[embedder(name)] = {
                    "embeddings": list(value),
                    "regenerate": False,
                }
        if vectors:
            body["_vectors"] = vectors
    return body


DEFAULT_EMBEDDER: Json = {"source": "huggingFace", "model": "BAAI/bge-small-en-v1.5"}
"""What ``options={"meilisearch": {"embedder": True}}`` uses: a small local
model Meilisearch downloads and runs itself, with no API key."""


def text_attribute(name: str) -> str:
    """The attribute holding the text Meilisearch embeds for vector field ``name``."""
    return f"sift_text_{name}"


def engine_embedder(declared: VectorField) -> Json | None:
    """The field's Meilisearch embedder settings, if Meilisearch embeds it."""
    configured = declared.options.get("meilisearch", {}).get("embedder")
    if not configured:
        return None
    settings = dict(DEFAULT_EMBEDDER if configured is True else configured)
    settings.setdefault(
        "documentTemplate", f"{{{{doc.{text_attribute(declared.name)}}}}}"
    )
    return settings


def engine_embedded(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, declared in vectors_of(index).items()
        if engine_embedder(declared) is not None
    )


def embedder(name: str) -> str:
    return f"sift_{name}"


def vectors_of(index: type["Index"]) -> dict[str, VectorField]:
    return {
        name: declared
        for name, declared in index.get_fields().items()
        if isinstance(declared, VectorField)
    }


def settings_for(index: type["Index"], ranking_rules: list[str]) -> Json:
    fields = index.get_fields()
    # Meilisearch ranks matches in earlier attributes higher; a stable sort
    # keeps declaration order among equal boosts.
    searchable = sorted(index.searchable_fields(), key=lambda boost: -boost.boost)
    filterable = {ID_FIELD}
    sortable = {ID_FIELD}
    for name, declared in fields.items():
        if declared.filterable or declared.facetable:
            filterable.add(name)
            filterable.add(attribute(index, name))
        if declared.sortable:
            sortable.add(attribute(index, name))
    geo = geo_field(index)
    if geo is not None and fields[geo].filterable:
        filterable.add(GEO_FIELD)
        filterable.add(GEOJSON_FIELD)
        sortable.add(GEO_FIELD)  # sorting by distance
    settings: Json = {
        "searchableAttributes": [boost.field for boost in searchable] or ["*"],
        "filterableAttributes": sorted(filterable),
        "sortableAttributes": sorted(sortable),
        "rankingRules": ["sort", *(rule for rule in ranking_rules if rule != "sort")],
    }
    localized = [
        {"attributePatterns": [name], "locales": [language.iso3]}
        for name, declared in fields.items()
        if (language := languages.get(getattr(element(declared), "language", None)))
    ]
    # Tokenization per language; Meilisearch doesn't stem.
    settings["localizedAttributes"] = localized or None
    vector_fields = vectors_of(index)
    if vector_fields:
        # Vectors come with the documents, unless Meilisearch embeds them.
        settings["embedders"] = {
            embedder(name): engine_embedder(declared)
            or {"source": "userProvided", "dimensions": declared.dims}
            for name, declared in vector_fields.items()
        }
    return settings


def quote(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def all_of(clauses: Iterable[str]) -> str | None:
    clauses = [clause for clause in clauses if clause]
    if not clauses:
        return None
    return " AND ".join(f"({clause})" for clause in clauses)


class FilterCompiler(Compiler[str]):
    """Sift filter nodes as a Meilisearch filter expression."""

    def __init__(self, index: type["Index"], alias: str) -> None:
        self.index = index
        self.alias = alias

    def _value(self, name: str, value: Any) -> str:
        inner = element(self.index.get_field(name))
        if inner.type_name in NUMERIC_SHADOW:
            return quote(number(inner, value))
        return quote(inner.to_json(value))

    @handles(And)
    def and_(self, node: And) -> str:
        return all_of(self.compile(child) for child in node.children) or "true"

    @handles(Or)
    def or_(self, node: Or) -> str:
        return " OR ".join(f"({self.compile(child)})" for child in node.children)

    @handles(Not)
    def not_(self, node: Not) -> str:
        return f"NOT ({self.compile(node.child)})"

    @handles(Compare)
    def compare(self, node: Compare) -> str:
        name = attribute(self.index, node.field)
        value = self._value(node.field, node.value)
        if node.op is Comparison.EQ:
            return f"{name} = {value}"
        if node.op is Comparison.NE:
            # NOT keeps documents without the field, like the other backends.
            return f"NOT {name} = {value}"
        return f"{name} {_COMPARISONS[node.op]} {value}"

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> str:
        values = ", ".join(self._value(node.field, value) for value in node.values)
        return f"{attribute(self.index, node.field)} IN [{values}]"

    @handles(Range)
    def range(self, node: Range) -> str:
        name = attribute(self.index, node.field)
        bounds = [
            f"{name} {symbol} {self._value(node.field, value)}"
            for symbol, value in ((">=", node.gte), ("<=", node.lte))
            if value is not None
        ]
        return " AND ".join(bounds) or f"{ID_FIELD} EXISTS"

    @handles(Exists)
    def exists(self, node: Exists) -> str:
        name = node.field
        return f"NOT ({name} NOT EXISTS OR {name} IS NULL OR {name} IS EMPTY)"

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> str:
        return f"{node.field} STARTS WITH {quote(node.value)}"

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> str:
        if node.field != geo_field(self.index):
            raise UnsupportedFeature(
                f"geo filters on {node.field!r}",
                backend=self.alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )
        return f"_geoRadius({node.lat!r}, {node.lon!r}, {node.km * 1000!r})"

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> str:
        if node.field != geo_field(self.index):
            raise UnsupportedFeature(
                f"geo filters on {node.field!r}",
                backend=self.alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )
        # Top-right corner first, then bottom-left.
        return (
            f"_geoBoundingBox([{node.top!r}, {node.right!r}], "
            f"[{node.bottom!r}, {node.left!r}])"
        )

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> str:
        if node.field != geo_field(self.index):
            raise UnsupportedFeature(
                f"geo filters on {node.field!r}",
                backend=self.alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )
        corners = ", ".join(f"[{lat!r}, {lon!r}]" for lat, lon in node.points)
        return f"_geoPolygon({corners})"

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> str:
        if not node.ids:
            return f"{ID_FIELD} NOT EXISTS"
        return f"{ID_FIELD} IN [{', '.join(quote(doc_id) for doc_id in node.ids)}]"

    @handles(TextNode)
    def text(self, node: TextNode) -> str:
        raise TypeError("Text queries belong in search(), not filter().")


@dataclass(frozen=True)
class TextQuery:
    q: str = ""
    params: Json = field(default_factory=dict)
    pinned: tuple[str, ...] = ()
    k: int | None = None
    """For nearest-vector searches: how many hits at most."""


def _check_similarity(index: type["Index"], name: str, alias: str) -> None:
    declared = index.get_field(name)
    assert isinstance(declared, VectorField)
    if declared.similarity is not Similarity.COSINE:
        raise UnsupportedFeature(
            f"{declared.similarity} vectors",
            backend=alias,
            hint="Meilisearch compares vectors by cosine similarity only.",
        )


def _profile_query(node: Node) -> TextNode | None:
    """A profile mixing ways of matching (``Or`` of the same text over
    different fields) as the one query Meilisearch takes: every field
    searched, the last word as a prefix if any field is matched as you type.
    Meilisearch always tolerates typos, and reads phrases as words here."""
    if not isinstance(node, Or) or not node.children:
        return None
    children = [child for child in node.children if isinstance(child, TextNode)]
    if len(children) != len(node.children):
        return None
    texts = {child.text for child in children}
    if len(texts) != 1:
        return None
    fields = tuple(
        dict.fromkeys(
            boost
            for child in sorted(
                children, key=lambda c: -max((b.boost for b in c.fields), default=1)
            )
            for boost in child.fields
        )
    )
    text = texts.pop()
    if any(isinstance(child, Autocomplete) for child in children):
        return Autocomplete(text, fields=fields)
    return Match(text, fields=fields)


def text_query(index: type["Index"], node: Node | None, alias: str) -> TextQuery:
    """The single query string (plus pinned ids) a spec's text query becomes."""
    if node is None or isinstance(node, Everything):
        return TextQuery()
    if isinstance(node, Pinned):
        inner = text_query(index, node.query, alias)
        if inner.k is not None:
            raise UnsupportedFeature(
                "pinning nearest-vector results",
                backend=alias,
                hint="Filter by DocumentIds instead, or pin on a text search.",
            )
        return replace(inner, pinned=node.ids)
    if isinstance(node, Nearest | NearestText):
        _check_similarity(index, node.field, alias)
        semantic = {"embedder": embedder(node.field), "semanticRatio": 1.0}
        if isinstance(node, NearestText):
            # Meilisearch embeds the query text with the field's embedder.
            return TextQuery(node.text, {"hybrid": semantic}, k=node.k)
        return TextQuery(
            "", {"vector": list(node.vector), "hybrid": semantic}, k=node.k
        )
    if isinstance(node, Hybrid):
        _check_similarity(index, node.vector.field, alias)
        text = text_query(index, node.text, alias)
        hybrid = {
            "embedder": embedder(node.vector.field),
            "semanticRatio": node.semantic_ratio,
        }
        params = {**text.params, "hybrid": hybrid}
        if isinstance(node.vector, Nearest):
            params["vector"] = list(node.vector.vector)
        return replace(text, params=params)
    merged = _profile_query(node)
    if merged is not None:
        node = merged
    if not isinstance(node, TextNode):
        raise UnsupportedFeature(
            f"{type(node).__qualname__} text queries",
            backend=alias,
            hint="Meilisearch takes one query string; combine words in one Match.",
        )
    params: Json = {}
    fields: tuple[FieldBoost, ...] = node.fields
    if isinstance(node, Autocomplete) and not fields:
        fields = index.autocomplete_fields()
    if fields:
        params["attributesToSearchOn"] = [boost.field for boost in fields]
    if isinstance(node, UserQuery):
        parsed = syntax.parse(node.text)
        # Meilisearch reads quotes and -exclusions itself; "or" it can't, so
        # such queries match any of the words instead of all of them.
        strategy = "last" if parsed.has_or else "all"
        return TextQuery(
            f"{syntax.to_string(parsed)} ", {**params, "matchingStrategy": strategy}
        )
    if isinstance(node, Phrase):
        return TextQuery(f'"{node.text.replace(chr(34), " ")}"', params)
    if isinstance(node, Autocomplete):
        # The last word is matched as a prefix; every word must match.
        return TextQuery(node.text, {**params, "matchingStrategy": "all"})
    strategy = (
        "all" if isinstance(node, Match) and node.operator is Operator.AND else "last"
    )
    # A trailing space stops Meilisearch from matching the last word as a prefix.
    q = node.text if isinstance(node, Fuzzy) else f"{node.text} "
    return TextQuery(q, {**params, "matchingStrategy": strategy})


def sort_keys(
    index: type["Index"], spec: "SearchSpec", alias: str
) -> list[tuple[str, bool]]:
    """(attribute, descending) pairs; a total order ending in the id unless by relevance."""
    keys = [
        (pair.split(":")[0], pair.endswith(":desc"))
        for pair in sort_for(index, spec, alias)
    ]
    if keys or spec.query is None:
        keys.append((ID_FIELD, False))
    return keys


def keyset(keys: list[tuple[str, bool]], values: Sequence[Any]) -> str:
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
            missing(n) if v is None else f"{n} = {quote(v)}"
            for (n, _), v in zip(keys[:position], values[:position], strict=True)
        ]
        later = (
            f"({name} {'<' if descending else '>'} {quote(value)} OR {missing(name)})"
        )
        clauses.append(" AND ".join([*equal, later]))
    return " OR ".join(f"({clause})" for clause in clauses) or f"{ID_FIELD} NOT EXISTS"


def sort_for(index: type["Index"], spec: "SearchSpec", alias: str) -> list[str]:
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
    pairs = []
    for item in items:
        direction = "desc" if item.descending else "asc"
        if item.origin is None:
            pairs.append(f"{attribute(index, item.field)}:{direction}")
            continue
        if item.field != geo_field(index):
            raise UnsupportedFeature(
                f"sorting by distance on {item.field!r}",
                backend=alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )
        lat, lon = item.origin
        pairs.append(f"_geoPoint({lat!r}, {lon!r}):{direction}")
    return pairs


@dataclass(frozen=True)
class PinnedPlan:
    """Extra queries for pinned ids.

    ``fetch`` gets the pinned documents that pass the filters, ``matching``
    counts those the text matches too, and ``counts`` counts all matches, so
    pinned documents are merged in front without being counted twice.
    """

    fetch: Json
    matching: Json
    counts: Json


@dataclass
class Plan:
    """The queries one search needs, sent together as a multi-search.

    ``main`` returns the hits; ``facets`` holds one query per disjunctive
    facet, without that facet's own selection.
    """

    main: Json
    pinned: PinnedPlan | None = None
    facets: dict[str, Json] = field(default_factory=dict)
    cursor_keys: list[tuple[str, bool]] = field(default_factory=list)
    common: Json = field(default_factory=dict)
    """The query string and its parameters, for follow-up queries."""
    narrowed: str | None = None
    """Filters plus facet selections, for follow-up queries."""
    counts: Json | None = None
    """On a cursor page: the total and facets without the cursor's filter,
    which only narrows the hits."""

    def queries(self) -> list[Json]:
        pinned = (
            [self.pinned.fetch, self.pinned.matching, self.pinned.counts]
            if self.pinned
            else []
        )
        counts = [self.counts] if self.counts is not None else []
        return [self.main, *counts, *pinned, *self.facets.values()]


def plan(index: type["Index"], spec: "SearchSpec", uid: str, alias: str) -> Plan:
    filters = FilterCompiler(index, alias)
    text = text_query(index, spec.query, alias)
    base = [filters.compile(node) for node in spec.filters]
    selections = {
        facet.field: filters.compile(AnyOf(facet.field, facet.selected))
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.selected
    }
    narrowed = all_of([*base, *selections.values()])
    facet_names = [facet.field for facet in spec.facets]
    common: Json = {"indexUid": uid, "q": text.q, **text.params}
    main: Json = {
        **common,
        "filter": narrowed,
        "showRankingScore": text.q != "" or text.k is not None,
    }
    if spec.collapse is not None:
        main["distinct"] = attribute(index, spec.collapse)
    result = Plan(main, common=common, narrowed=narrowed)
    keys = sort_keys(index, spec, alias)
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
        main["sort"] = [f"{name}:{'desc' if desc else 'asc'}" for name, desc in keys]
    if keys and not by_distance and not text.pinned:
        result.cursor_keys = keys
        if spec.after is not None:
            main["filter"] = all_of([narrowed or "", keyset(keys, spec.after)])
            result.counts = {**common, "filter": narrowed, "page": 1, "hitsPerPage": 0}
    if spec.fields is not None:
        # Sort fields too: cursors are built from the last hit's values.
        sorted_by = [
            attribute(index, item.field)
            for item in spec.sort
            if item.field != SCORE and item.origin is None
        ]
        main["attributesToRetrieve"] = list(
            dict.fromkeys([*spec.fields, *sorted_by, ID_FIELD])
        )
    if spec.highlight:
        main["attributesToHighlight"] = list(spec.highlight)
        main["highlightPreTag"] = highlight.START
        main["highlightPostTag"] = highlight.END
    disjunctive = {
        facet.field
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.multi and facet.selected
    }
    plain_facets = [name for name in facet_names if name not in disjunctive]
    if spec.collapse is not None:
        # distinct would count groups; facets count documents everywhere.
        for name in plain_facets:
            result.facets[name] = {
                **common,
                "filter": narrowed,
                "facets": [name],
                "page": 1,
                "hitsPerPage": 0,
            }
        plain_facets = []
    for name in sorted(disjunctive):
        others = [s for field_name, s in selections.items() if field_name != name]
        result.facets[name] = {
            **common,
            "filter": all_of([*base, *others]),
            "facets": [name],
            "page": 1,
            "hitsPerPage": 0,
        }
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
            "filter": all_of([narrowed or "", pinned_filter]),
            "limit": len(text.pinned),
        },
        matching={
            **common,
            "filter": all_of([narrowed or "", pinned_filter]),
            "page": 1,
            "hitsPerPage": 0,
        },
        counts={
            **common,
            "filter": narrowed,
            "page": 1,
            "hitsPerPage": 0,
            **({"facets": plain_facets} if plain_facets else {}),
        },
    )
    # Offsets are fixed up in execute(), once we know how many pins passed.
    main.update(
        filter=all_of([narrowed or "", f"NOT ({pinned_filter})"]),
        offset=start,
        limit=spec.page_size,
    )
    return result


class MeilisearchRebuild(Rebuild):
    """Fill a staging index, then swap it with the live one in one task.

    The staging index has a fixed name, ``<uid>__rebuild``, so every
    process can see that a rebuild is running and write to it too.
    """

    def __init__(self, backend: "MeilisearchBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.live = backend.index_uid(index)
        self.staging = staging_uid(self.live)
        if backend.index_exists(self.staging):
            backend.wait(backend.client.delete_index(self.staging))  # interrupted
        backend.create_index(index, self.staging)
        backend.note_rebuild(index, self.staging)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.add_documents(self.staging, self.index, list(docs))

    def promote(self) -> None:
        client = self.backend.client
        if self.backend.index_exists(self.live):
            self.backend.wait(
                client.swap_indexes([{"indexes": [self.live, self.staging]}])
            )
            self.backend.wait(client.delete_index(self.staging))
        else:
            self.backend.wait(
                client.swap_indexes(
                    [{"indexes": [self.staging, self.live], "rename": True}]
                )
            )
        self.backend.note_rebuild(self.index, None)

    def abort(self) -> None:
        self.backend.wait(self.backend.client.delete_index(self.staging))
        self.backend.note_rebuild(self.index, None)


def staging_uid(uid: str) -> str:
    return f"{uid}__rebuild"


class MeilisearchBackend(BaseBackend):
    family = "meilisearch"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.SORT_GEO,
                Feature.FACET_TERMS,
                Feature.FACET_SEARCH,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.VECTOR_SEARCH,
                Feature.SYNONYMS,
                Feature.STOPWORDS,
                Feature.CURSOR_PAGINATION,
                Feature.COLLAPSE,
                Feature.USER_SYNTAX,
            }
        ),
        emulated=frozenset(
            {
                Feature.PINNED,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.SUGGEST,
            }
        ),
        write_visibility=WriteVisibility.TASK,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.url: str = self.options.get("url", "http://localhost:7700")
        self.api_key: str | None = self.options.get("api_key")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.index_settings: Json = dict(self.options.get("index_settings", {}))
        self.max_total_hits = int(self.options.get("max_total_hits", 1000))
        self.max_values_per_facet = int(self.options.get("max_values_per_facet", 100))
        self.task_timeout = float(self.options.get("task_timeout", 30))
        self.features = replace(
            type(self).features, limits=Limits(max_total_hits=self.max_total_hits)
        )
        self._client: meilisearch.Client | None = None
        self._ranking_rules: list[str] | None = None

    @property
    def client(self) -> meilisearch.Client:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = meilisearch.Client(self.url, self.api_key)
        return self._client

    def index_uid(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def wait(self, task: Any, timeout: float | None = None) -> None:
        seconds = self.task_timeout if timeout is None else timeout
        done = self.client.wait_for_task(
            task.task_uid, timeout_in_ms=int(seconds * 1000)
        )
        if done.status != "succeeded":
            raise TaskFailed(f"Meilisearch task {done.uid} {done.status}: {done.error}")

    def index_exists(self, uid: str) -> bool:
        try:
            self.client.get_raw_index(uid)
        except MeilisearchApiError as exc:
            if exc.code == "index_not_found":
                return False
            raise
        return True

    def ranking_rules(self) -> list[str]:
        """The server's default ranking rules; their names changed across versions."""
        if self._ranking_rules is None:
            probe = f"{self.index_prefix}sift_probe_{uuid.uuid4().hex[:8]}"
            self.wait(self.client.create_index(probe, {"primaryKey": ID_FIELD}))
            try:
                self._ranking_rules = self.client.index(probe).get_ranking_rules()
            finally:
                self.wait(self.client.delete_index(probe))
        return self._ranking_rules

    def create_index(self, index: type["Index"], uid: str) -> None:
        if not self.index_exists(uid):
            self.wait(self.client.create_index(uid, {"primaryKey": ID_FIELD}))
        settings = {
            **settings_for(index, self.ranking_rules()),
            "synonyms": synonyms.pairs(synonyms.rules.for_index(index)),
            "stopWords": sorted(stopwords.rules.for_index(index)),
            "pagination": {"maxTotalHits": self.max_total_hits},
            "faceting": {"maxValuesPerFacet": self.max_values_per_facet},
            **self.index_settings,
        }
        self.wait(self.client.index(uid).update_settings(settings))

    def setup(self, index: type["Index"]) -> None:
        self.create_index(index, self.index_uid(index))

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        self.wait(
            self.client.index(self.index_uid(index)).update_stop_words(sorted(words))
        )

    def set_synonyms(self, index: type["Index"], rules: Any) -> None:
        self.wait(
            self.client.index(self.index_uid(index)).update_synonyms(
                synonyms.pairs(rules)
            )
        )

    def add_documents(
        self, uid: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if not docs:
            return WriteResult(self.alias, 0)
        task = self.client.index(uid).add_documents(
            [to_meili(index, doc) for doc in docs], primary_key=ID_FIELD
        )
        return WriteResult(
            self.alias, len(docs), waiter=lambda timeout: self.wait(task, timeout)
        )

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return self.add_documents(self.index_uid(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return self._delete_in(self.index_uid(index), index, ids)

    def _delete_in(self, uid: str, index: type["Index"], ids: list[str]) -> WriteResult:
        if not ids:
            return WriteResult(self.alias, 0)
        # By filter: deleting by id list is deprecated in the client.
        task = self.client.index(uid).delete_documents(
            filter=FilterCompiler(index, self.alias).compile(DocumentIds(tuple(ids)))
        )
        return WriteResult(
            self.alias, len(ids), waiter=lambda timeout: self.wait(task, timeout)
        )

    def _clear(self, index: type["Index"]) -> WriteResult:
        task = self.client.index(self.index_uid(index)).delete_all_documents()
        return WriteResult(
            self.alias, 0, waiter=lambda timeout: self.wait(task, timeout)
        )

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return MeilisearchRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        staging = staging_uid(self.index_uid(index))
        return staging if self.index_exists(staging) else None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.add_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self._delete_in(target, index, ids)

    def plan(self, index: type["Index"], spec: "SearchSpec") -> Plan:
        result = plan(index, spec, self.index_uid(index), self.alias)
        for hook in spec.native:
            result.main = hook(dict(result.main)) or result.main
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for the admin sandbox."""
        return {"queries": self.plan(index, spec).queries()}

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        results = self._search(index, spec)
        histograms = self._histograms(index, spec)
        if not histograms:
            return results
        return replace(results, facets=FacetResults({**results.facets, **histograms}))

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Meilisearch's facet search, within the search's query and filters.

        Its matching is typo tolerant; values without a word starting with
        ``prefix`` are dropped, so results agree with other backends.
        """
        search_plan = self.plan(index, spec)
        common = search_plan.common
        if element(index.get_field(field)).type_name not in TEXT_TYPES or (
            "vector" in common or "hybrid" in common
        ):
            return super()._facet_values(index, spec, field, prefix, size)
        params: Json = {
            key: common[key]
            for key in ("q", "matchingStrategy", "attributesToSearchOn")
            if key in common
        }
        params["filter"] = search_plan.narrowed
        params["exhaustiveFacetCount"] = True
        response = self.client.index(self.index_uid(index)).facet_search(
            attribute(index, field), prefix, params
        )
        hits = sorted(
            response["facetHits"], key=lambda hit: (-hit["count"], str(hit["value"]))
        )
        return [
            Bucket(hit["value"], hit["count"])
            for hit in hits
            if value_matches(hit["value"], prefix)
        ][:size]

    def _histograms(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> dict[str, FacetResult]:
        """Histogram, range and stats facets, emulated with follow-up queries.

        First each field's min and max where needed (``facetStats``), then
        one count query per bucket or range, sent together.
        """
        facets = [
            facet
            for facet in spec.facets
            if isinstance(facet, HistogramFacet | RangeFacet | StatsFacet)
        ]
        if not facets:
            return {}
        search_plan = plan(index, spec, self.index_uid(index), self.alias)
        base = {
            **search_plan.common,
            "filter": search_plan.narrowed,
            "page": 1,
            "hitsPerPage": 0,
        }
        needs_stats = [
            facet
            for facet in facets
            if not isinstance(facet, RangeFacet) or facet.stats
        ]
        responses = (
            self.client.multi_search(
                [{**base, "facets": [attribute(index, f.field)]} for f in needs_stats]
            )["results"]
            if needs_stats
            else []
        )
        bounds = {
            facet.field: (response.get("facetStats") or {}).get(
                attribute(index, facet.field)
            )
            for facet, response in zip(needs_stats, responses, strict=True)
        }
        planned: list[tuple[str, Any, Any, Any]] = []  # field, key, lower, upper
        for facet in facets:
            declared = element(index.get_field(facet.field))
            if isinstance(facet, HistogramFacet):
                found = bounds.get(facet.field)
                if found is None:
                    continue
                buckets = histogram_buckets(
                    declared, facet, found["min"], found["max"], backend=self.alias
                )
                planned += [(facet.field, b.key, b.lower, b.upper) for b in buckets]
            elif isinstance(facet, RangeFacet):
                planned += [
                    (
                        facet.field,
                        (lower, upper),
                        None if lower is None else stored_number(declared, lower),
                        None if upper is None else stored_number(declared, upper),
                    )
                    for lower, upper in facet.ranges
                ]

        def bounded(name: str, lower: Any, upper: Any) -> str:
            attr = attribute(index, name)
            parts = [
                *([f"{attr} >= {quote(lower)}"] if lower is not None else []),
                *([f"{attr} < {quote(upper)}"] if upper is not None else []),
            ]
            return " AND ".join(parts) or f"{attr} EXISTS"

        counts = (
            self.client.multi_search(
                [
                    {
                        **base,
                        "filter": all_of(
                            [search_plan.narrowed or "", bounded(name, lo, hi)]
                        ),
                    }
                    for name, _, lo, hi in planned
                ]
            )["results"]
            if planned
            else []
        )
        found_buckets: dict[str, list[Bucket]] = {facet.field: [] for facet in facets}
        for (name, key, _, _), response in zip(planned, counts, strict=True):
            found_buckets[name].append(Bucket(key, response["totalHits"]))
        results = {}
        for facet in facets:
            declared = element(index.get_field(facet.field))
            stats = None
            if facet.field in bounds:
                found = bounds[facet.field] or {}
                stats = Stats(
                    from_number(declared, found.get("min")),
                    from_number(declared, found.get("max")),
                )
            if isinstance(facet, HistogramFacet):
                nonempty = tuple(b for b in found_buckets[facet.field] if b.count)
                results[facet.field] = FacetResult(facet.field, nonempty)
            elif isinstance(facet, RangeFacet):
                results[facet.field] = FacetResult(
                    facet.field, tuple(found_buckets[facet.field]), stats
                )
            else:
                results[facet.field] = FacetResult(facet.field, (), stats)
        return results

    def _search[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        search_plan = self.plan(index, spec)
        extra = search_plan.pinned
        if extra is None:
            responses = self.client.multi_search(search_plan.queries())["results"]
            return self._results(index, spec, search_plan, responses)
        # Pinned documents fill the first slots; fetch them first to know how
        # far the main query's window shifts.
        pinned, matching = self.client.multi_search([extra.fetch, extra.matching])[
            "results"
        ]
        start = (spec.page - 1) * spec.page_size
        found = len(pinned["hits"])
        search_plan.main.update(
            offset=max(0, start - found),
            limit=max(0, spec.page_size - max(0, found - start)),
        )
        rest = [search_plan.main, extra.counts, *search_plan.facets.values()]
        responses = self.client.multi_search(rest)["results"]
        return self._results(
            index, spec, search_plan, [responses[0], pinned, matching, *responses[1:]]
        )

    def _results[I: "Index"](
        self,
        index: type[I],
        spec: "SearchSpec",
        search_plan: Plan,
        responses: list[Json],
    ) -> "Results[I]":
        main, *rest = responses
        hits = [
            self._hit(index, spec, raw, keys=search_plan.cursor_keys)
            for raw in main["hits"]
        ]
        distribution = dict(main.get("facetDistribution") or {})
        if search_plan.pinned is not None:
            pinned, matching, counts, *facet_responses = rest
            order = {doc_id: n for n, doc_id in enumerate(index_pins(spec))}
            pinned_hits = sorted(
                (self._hit(index, spec, raw, pinned=True) for raw in pinned["hits"]),
                key=lambda hit: order.get(hit.id, len(order)),
            )
            start = (spec.page - 1) * spec.page_size
            hits = pinned_hits[start : start + spec.page_size] + hits
            total = counts["totalHits"] + len(pinned["hits"]) - matching["totalHits"]
            distribution.update(counts.get("facetDistribution") or {})
        elif search_plan.counts is not None:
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
        for name, response in zip(search_plan.facets, facet_responses, strict=True):
            distribution[name] = (response.get("facetDistribution") or {}).get(name, {})
        facets = {
            facet.field: self._facet(index, facet, distribution.get(facet.field, {}))
            for facet in spec.facets
            if isinstance(facet, TermsFacet)
        }
        return Results(
            index=index,
            spec=spec,
            hits=tuple(hits),
            total=total,
            total_is_exact=total < self.max_total_hits,
            facets=FacetResults(facets),
            raw=responses if len(responses) > 1 else main,
        )

    def _hit[I: "Index"](
        self,
        index: type[I],
        spec: "SearchSpec",
        raw: Json,
        *,
        pinned: bool = False,
        keys: Sequence[tuple[str, bool]] = (),
    ) -> Hit[I]:
        data = {name: raw.get(name) for name in index.get_fields()}
        doc_id = str(raw[ID_FIELD])
        formatted = raw.get("_formatted") or {}
        highlights = {}
        for name in spec.highlight:
            value = formatted.get(name)
            fragments = value if isinstance(value, list) else [value]
            marked = tuple(
                part
                for fragment in fragments
                if isinstance(fragment, str) and highlight.has_match(fragment)
                for part in highlight.fragments(fragment, spec.snippets)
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

    def _facet(
        self, index: type["Index"], facet: TermsFacet, distribution: Mapping[str, int]
    ) -> FacetResult:
        inner = element(index.get_field(facet.field))
        ranked = sorted(distribution.items(), key=lambda item: (-item[1], item[0]))
        counts = {facet_value(inner, key): count for key, count in ranked[: facet.size]}
        for value in facet.selected:
            counts.setdefault(value, distribution.get(str(inner.to_json(value)), 0))
        selected = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(value, count, value in selected)
                for value, count in counts.items()
            ),
        )

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Words that typo-tolerant searches for each typed word actually matched.

        Meilisearch has no suggestion API, but it reports where each hit
        matched (``_matchesPosition``); those words, counted over the top
        hits, are the candidates.
        """
        uid = self.index_uid(index)
        queries = [
            {
                "indexUid": uid,
                # A trailing space: no prefix matching, only whole words and typos.
                "q": f"{word} ",
                "attributesToSearchOn": fields,
                "attributesToRetrieve": fields,
                "showMatchesPosition": True,
                "limit": 25,
            }
            for word in words
        ]
        responses = self.client.multi_search(queries)["results"]
        found: dict[str, dict[str, int]] = {}
        for word, response in zip(words, responses, strict=True):
            counts: dict[str, int] = {}
            for hit in response["hits"]:
                matched = set()
                for name, positions in (hit.get("_matchesPosition") or {}).items():
                    value = hit.get(name.split(".")[0])
                    texts = value if isinstance(value, list) else [value]
                    for text in texts:
                        if not isinstance(text, str):
                            continue
                        encoded = text.encode()
                        for position in positions:
                            start, length = position["start"], position["length"]
                            token = encoded[start : start + length].decode(
                                errors="ignore"
                            )
                            matched.update(spelling.typed_words(token))
                for token in matched:
                    counts[token] = counts.get(token, 0) + 1
            found[word] = counts
        return found

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        return engine_embedded(index)

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        # Meilisearch's hybrid search, unless pins (emulated) or a sort or
        # cursor (which hybrid ranking can't follow) are involved.
        return (
            isinstance(spec.query, Hybrid)
            and isinstance(spec.query.text, TextNode)
            and not spec.sort
            and spec.after is None
        )

    def check(self) -> list[Issue]:
        try:
            self.client.health()
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            return [
                Issue(
                    Level.WARNING,
                    f"Meilisearch at {self.url} is unreachable: {exc}",
                    id="sift.W010",
                )
            ]
        return []

    def close(self) -> None:
        self._client = None


def index_pins(spec: "SearchSpec") -> tuple[str, ...]:
    query = spec.query
    return query.ids if isinstance(query, Pinned) else ()
