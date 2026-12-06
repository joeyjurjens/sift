"""Shared implementation of the Elasticsearch-family backends.

Elasticsearch and OpenSearch share their query language (they forked at
Elasticsearch 7.10), so the compilers here produce plain query JSON and the
backend logic — mappings, facets, alias-based rebuilds, response parsing —
lives in ``ESFamilyBackend``. Subclasses only provide client calls and the
DSL object that ``Search.native()`` hooks receive, so neither backend needs
the other's client installed.

Each sift index is an *alias* pointing at a physical index named
``<alias>-<random suffix>``. Rebuilds fill a fresh physical index and move
the alias in one atomic call, which is also how mapping changes are applied:
``setup()`` only adds fields, and refuses incompatible changes with a hint
to rebuild.
"""

import asyncio
import datetime as dt
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

from sift.backends.base import highlight, variants
from sift.backends.base.base import FACET_SCAN, BaseBackend, Rebuild, WriteResult
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    WriteVisibility,
)
from sift.backends.base.pinning import PINNED_SCORE
from sift.exceptions import ConfigurationError, UnsupportedFeature
from sift.query.cursor import InvalidCursor
from sift.query.embedding import find_text
from sift.query.facets import (
    TEXT_TYPES,
    Bucket,
    CalendarInterval,
    Facet,
    FacetResult,
    HistogramFacet,
    RangeFacet,
    Stats,
    StatsFacet,
    TermsFacet,
    value_matches,
)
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
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Range,
    Similarity,
    SimilarTo,
    StartsWith,
    TextNode,
    Within,
)
from sift.query.ranking import Boost
from sift.query.sorting import SCORE, by_score
from sift.results import FacetResults, Hit, Results
from sift.schema.fields import Field, ListField, TextField, VectorField
from sift.schema.index import Document
from sift.schema.objects import ElementsField, nested_parent
from sift.text import analysis, languages
from sift.text.analysis import Analyzer, Stage

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Json = dict[str, Any]

_MAPPING_TYPES: dict[str, Json] = {
    "text": {"type": "text"},
    "keyword": {"type": "keyword"},
    "integer": {"type": "long"},
    "float": {"type": "double"},
    "decimal": {"type": "double"},
    "boolean": {"type": "boolean"},
    "date": {"type": "date"},
    "datetime": {"type": "date"},
    "geo_point": {"type": "geo_point"},
}
_RANGE_KEYS = {
    Comparison.GT: "gt",
    Comparison.GTE: "gte",
    Comparison.LT: "lt",
    Comparison.LTE: "lte",
}
# Stats of these types are read back from strings in these formats.
_STAT_FORMATS = {"date": "yyyy-MM-dd", "datetime": "strict_date_time"}
# Terms buckets of these types are read from key_as_string, not the raw key.
_STRING_KEYS = {"boolean", "date", "datetime"}
ID_FIELD = "sift_id"
_INVALID_NAME = re.compile(r'[\\/*?"<>| ,#:]')


def _element(field: Field[Any]) -> Field[Any]:
    return field.inner if isinstance(field, ListField) else field


def mapping_for(
    index: type["Index"], family: str, dims: Mapping[str, int] | None = None
) -> Json:
    """The mapping for an index's fields.

    A field's ``options[family]`` (e.g. ``options={"elasticsearch":
    {"analyzer": "dutch"}}``) is merged into its mapping. Analyzers and
    normalizers may be DSL objects (``elasticsearch.dsl.analyzer(...)``);
    the mapping gets their names and ``analysis_for()`` their definitions.
    """
    properties: dict[str, Json] = {}
    autocomplete = _autocomplete_names(index)
    natives = native_variants(index)
    for name, field in index.get_fields().items():
        if nested_parent(field) is not None:
            continue  # mapped inside its nested field, copied to the root
        if name in natives:
            continue  # a multi-field of its source, below
        if isinstance(field, ElementsField):
            nested = field.parent
            properties[name] = {
                "type": "nested",
                # Sub-fields are also indexed on the document itself, so
                # filters and facets on variants.color work without match().
                "include_in_root": True,
                "properties": {
                    attr: _field_mapping(leaf, family, autocomplete=False)
                    for attr, leaf in nested.leaves.items()
                },
            }
            continue
        properties[name] = _field_mapping(
            field,
            family,
            autocomplete=name in autocomplete,
            dims=(dims or {}).get(name),
        )
    # Variants the engine fills: a multi-field of their source, and an alias
    # under their own name, so searches, filters, sorting, facets and
    # highlights name them as everywhere else.
    fields = index.get_fields()
    for name, source in natives.items():
        properties[source].setdefault("fields", {})[name] = _field_mapping(
            fields[name], family, autocomplete=False
        )
        properties[name] = {"type": "alias", "path": native_path(name, source)}
    # The document id as a sortable keyword: the tiebreak that makes cursor
    # pagination exact (Elasticsearch 9 can't sort on _id).
    properties[ID_FIELD] = {"type": "keyword"}
    return {"dynamic": False, "properties": properties}


MAX_ANALYZE_TEXT = 2000
"""Characters an analyzer preview takes."""

ENGINE_OPTIONS = frozenset({"model"})
"""Field option keys that configure the engine's embedding, not the mapping."""


def _field_mapping(
    field: Field[Any], family: str, *, autocomplete: bool, dims: int | None = None
) -> Json:
    if isinstance(field, VectorField):
        options = {
            key: value
            for key, value in field.options.get(family, {}).items()
            if key not in ENGINE_OPTIONS
        }
        return {**_vector_mapping(field, family, dims), **options}
    mapping = dict(_MAPPING_TYPES[_element(field).type_name])
    if autocomplete:
        # A text field plus prefix-friendly shingle subfields.
        mapping = {"type": "search_as_you_type"}
    inner = _element(field)
    language = languages.get(getattr(inner, "language", None))
    if mapping.get("type") in ("text", "search_as_you_type"):
        if inner.analyzer is not None:
            # A configured analyzer; searches skip its index-only steps.
            mapping["analyzer"] = analysis.engine_name(inner.analyzer)
            mapping["search_analyzer"] = analysis.search_name(inner.analyzer)
        elif language is not None:
            # The language's built-in analyzer, unless the options name another.
            mapping["analyzer"] = language.elasticsearch
    mapping.update(field.options.get(family, {}))
    return _named(mapping)


def native_variants(index: type["Index"]) -> dict[str, str]:
    """The variants the engine fills (``sift.backends.base.variants``), except
    those completed as you type: their ``search_as_you_type`` subfields
    can't be reached through an alias."""
    autocomplete = _autocomplete_names(index)
    return {
        name: source
        for name, source in variants.native_variants(index).items()
        if name not in autocomplete and source not in autocomplete
    }


def native_path(name: str, source: str) -> str:
    """Where a natively filled variant lives: a multi-field of its source."""
    return f"{source}.{name}"


def concrete_name(index: type["Index"], name: str) -> str:
    """The field the engine holds for ``name``: a natively filled variant's
    multi-field, for the APIs that don't follow aliases (analyze, the term
    suggester); ``name`` itself otherwise."""
    source = native_variants(index).get(name)
    return native_path(name, source) if source is not None else name


def source_for(index: type["Index"], doc: Document) -> Json:
    """A document's ``_source``. Nested fields' sub-fields are left out:
    Elasticsearch derives them from the elements (``include_in_root``); so
    are variants it fills from their source (``native_variants``)."""
    data = variants.without(index.to_json(doc.data), native_variants(index))
    for name, field in index.get_fields().items():
        if nested_parent(field) is not None:
            del data[name]
    return {**data, ID_FIELD: doc.id}


def _is_analysis(value: Any) -> bool:
    return callable(getattr(value, "get_analysis_definition", None))


def _named(mapping: Json) -> Json:
    """``mapping`` with DSL analysis objects replaced by their names."""
    named: Json = {}
    for key, value in mapping.items():
        if _is_analysis(value):
            named[key] = value.to_dict()
        elif key == "fields" and isinstance(value, dict):
            named[key] = {sub: _named(spec) for sub, spec in value.items()}
        else:
            named[key] = value
    return named


def _analysis_objects(mapping: Json) -> Iterable[Any]:
    for key, value in mapping.items():
        if _is_analysis(value):
            yield value
        elif key == "fields" and isinstance(value, dict):
            for spec in value.values():
                yield from _analysis_objects(spec)


def _merge(base: Json, extra: Json) -> Json:
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def analysis_for(index: type["Index"], family: str) -> Json:
    """The ``analysis`` settings the fields' DSL analyzers and normalizers need."""
    definitions: Json = {}
    seen: dict[str, Analyzer] = {}
    for field in index.get_fields().values():
        for item in _analysis_objects(dict(field.options.get(family, {}))):
            definitions = _merge(definitions, item.get_analysis_definition())
        configured = _element(field).analyzer
        if configured is not None:
            other = seen.setdefault(configured.name, configured)
            if other.fingerprint != configured.fingerprint:
                raise ConfigurationError(
                    f"{index._meta.name} uses two different analyzers named "
                    f"{configured.name!r}; engines would know both as "
                    f"{analysis.engine_name(configured)!r}. Rename one."
                )
            definitions = _merge(
                definitions, analysis.elasticsearch_definition(configured)
            )
    return definitions


def _vector_mapping(field: VectorField, family: str, dims: int | None = None) -> Json:
    size = dims if dims is not None else field.dims
    if family == "opensearch":
        space = {
            Similarity.COSINE: "cosinesimil",
            Similarity.DOT_PRODUCT: "innerproduct",
            Similarity.L2: "l2",
        }[field.similarity]
        return {
            "type": "knn_vector",
            "dimension": size,
            # Lucene's HNSW filters while searching, so filtered searches
            # still find k neighbours.
            "method": {"name": "hnsw", "engine": "lucene", "space_type": space},
        }
    similarity = {
        Similarity.COSINE: "cosine",
        Similarity.DOT_PRODUCT: "dot_product",
        Similarity.L2: "l2_norm",
    }[field.similarity]
    return {
        "type": "dense_vector",
        "dims": size,
        "index": True,
        "similarity": similarity,
    }


def has_vectors(index: type["Index"]) -> bool:
    return any(isinstance(f, VectorField) for f in index.get_fields().values())


def _autocomplete_names(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, field in index.get_fields().items()
        if isinstance(field, TextField) and field.autocomplete
    )


def _each_word(text: str, fields: list[str]) -> Json:
    """Every whitespace-separated word of ``text``, each in any of ``fields``.

    A word the analyzer drops (a stopword) leaves no terms; ``zero_terms_query``
    keeps it from vetoing the whole search.
    """
    return _bool(
        must=[
            {
                "multi_match": {
                    "query": word,
                    "fields": fields,
                    "type": "most_fields",
                    "operator": "and",
                    "zero_terms_query": "all",
                }
            }
            for word in text.split()
        ]
    )


def _bool(**clauses: list[Json]) -> Json:
    return {"bool": clauses}


class FilterCompiler(Compiler[Json]):
    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _value(self, name: str, value: Any) -> Any:
        return _element(self.index.get_field(name)).to_json(value)

    @handles(And)
    def and_(self, node: And) -> Json:
        return _bool(filter=[self.compile(child) for child in node.children])

    @handles(Or)
    def or_(self, node: Or) -> Json:
        return {
            "bool": {
                "should": [self.compile(child) for child in node.children],
                "minimum_should_match": 1,
            }
        }

    @handles(Not)
    def not_(self, node: Not) -> Json:
        return _bool(must_not=[self.compile(node.child)])

    @handles(Compare)
    def compare(self, node: Compare) -> Json:
        value = self._value(node.field, node.value)
        if node.op is Comparison.EQ:
            return {"term": {node.field: value}}
        if node.op is Comparison.NE:
            # must_not keeps documents without the field, like the other backends.
            return _bool(must_not=[{"term": {node.field: value}}])
        return {"range": {node.field: {_RANGE_KEYS[node.op]: value}}}

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Json:
        return {
            "terms": {node.field: [self._value(node.field, v) for v in node.values]}
        }

    @handles(Range)
    def range(self, node: Range) -> Json:
        bounds = {
            key: self._value(node.field, value)
            for key, value in (("gte", node.gte), ("lte", node.lte))
            if value is not None
        }
        return {"range": {node.field: bounds}} if bounds else {"match_all": {}}

    @handles(Exists)
    def exists(self, node: Exists) -> Json:
        return {"exists": {"field": node.field}}

    @handles(Within)
    def within(self, node: Within) -> Json:
        return {"nested": {"path": node.path, "query": self.compile(node.child)}}

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Json:
        return {"prefix": {node.field: node.value}}

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Json:
        return {
            "geo_distance": {
                "distance": f"{node.km}km",
                node.field: {"lat": node.lat, "lon": node.lon},
            }
        }

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> Json:
        return {
            "geo_bounding_box": {
                node.field: {
                    "top_left": {"lat": node.top, "lon": node.left},
                    "bottom_right": {"lat": node.bottom, "lon": node.right},
                }
            }
        }

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> Json:
        ring = [[lon, lat] for lat, lon in node.points]
        ring.append(ring[0])  # GeoJSON rings are closed
        shape = {"type": "polygon", "coordinates": [ring]}
        return {"geo_shape": {node.field: {"shape": shape, "relation": "intersects"}}}

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Json:
        return {"ids": {"values": list(node.ids)}}

    @handles(TextNode)
    def text(self, node: TextNode) -> Json:
        raise TypeError("Text queries belong in search(), not filter().")


class TextCompiler(Compiler[Json]):
    def __init__(
        self,
        default_fields: tuple[FieldBoost, ...],
        shingled: frozenset[str] = frozenset(),
        native_pinned: bool = False,
        family: str = "elasticsearch",
        filters: list[Json] | None = None,
        models: Mapping[str, str] | None = None,
    ) -> None:
        self.default_fields = default_fields
        self.shingled = shingled
        self.native_pinned = native_pinned
        self.family = family
        self.filters = filters or []
        self.models = dict(models or {})

    @handles(NearestText)
    def nearest_text(self, node: NearestText) -> Json:
        model = self.models.get(node.field)
        if model is None:
            raise TypeError(f"{node.field!r} isn't embedded by the engine.")
        clause: Json = {"query_text": node.text, "model_id": model, "k": node.k}
        if self.filters:
            clause["filter"] = _bool(filter=self.filters)
        return {"neural": {node.field: clause}}

    @handles(Nearest)
    def nearest(self, node: Nearest) -> Json:
        # Filters go inside the kNN query too, so neighbours are picked among
        # matching documents rather than filtered out afterwards.
        if self.family == "opensearch":
            clause: Json = {"vector": list(node.vector), "k": node.k}
            if self.filters:
                clause["filter"] = _bool(filter=self.filters)
            return {"knn": {node.field: clause}}
        return {
            "knn": {
                "field": node.field,
                "query_vector": list(node.vector),
                "k": node.k,
                "num_candidates": min(10_000, max(100, node.k * 2)),
                **({"filter": self.filters} if self.filters else {}),
            }
        }

    @handles(Everything)
    def everything(self, node: Everything) -> Json:
        return {"match_all": {}}

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Json:
        organic = self.compile(node.query)
        if self.native_pinned:
            return {"pinned": {"ids": list(node.ids), "organic": organic}}
        # Emulated: each pinned id matches on its own with a score above any
        # real relevance score, decreasing in pin order.
        return {
            "bool": {
                "should": [
                    organic,
                    *(
                        {
                            "constant_score": {
                                "filter": {"ids": {"values": [doc_id]}},
                                "boost": PINNED_SCORE - position,
                            }
                        }
                        for position, doc_id in enumerate(node.ids)
                    ),
                ],
                "minimum_should_match": 1,
            }
        }

    def _fields(self, node: TextNode) -> list[str]:
        return [
            f"{boost.field}^{boost.boost}"
            for boost in node.fields or self.default_fields
        ]

    @handles(Match)
    def match(self, node: Match) -> Json:
        # most_fields sums the per-field scores, like the database backends.
        fields = self._fields(node)
        if node.operator is Operator.AND:
            # multi_match's "and" holds per field; every word must be found,
            # but each may be in another field (a title word, a body word).
            return _each_word(node.text, fields)
        return {
            "multi_match": {
                "query": node.text,
                "fields": fields,
                "type": "most_fields",
                "operator": node.operator.value,
            }
        }

    @handles(SimilarTo)
    def similar_to(self, node: SimilarTo) -> Json:
        # more_like_this can't read search_as_you_type (autocomplete) fields.
        fields = [
            boost.field
            for boost in node.fields or self.default_fields
            if boost.field not in self.shingled
        ]
        if not fields:
            raise UnsupportedFeature(
                "more like this on autocomplete fields only",
                backend="elasticsearch",
                hint="Include a field without autocomplete=True.",
            )
        return {
            "more_like_this": {
                "fields": fields,
                "like": [{"_id": doc_id} for doc_id in node.ids],
                "max_query_terms": node.terms,
                # Small indexes would otherwise find no term frequent enough.
                "min_term_freq": 1,
                "min_doc_freq": 1,
            }
        }

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> Json:
        fields = []
        for boost in node.fields or self.default_fields:
            names = [boost.field]
            if boost.field in self.shingled:
                names += [f"{boost.field}._2gram", f"{boost.field}._3gram"]
            fields += [f"{name}^{boost.boost}" for name in names]
        words = node.text.split()
        last = {
            "multi_match": {
                "query": words[-1] if words else node.text,
                "fields": fields,
                "type": "bool_prefix",
            }
        }
        if len(words) < 2:
            return last
        # The typed words before the last are whole words, each in any field;
        # the whole text again scores word order (the shingled fields).
        whole = {
            "multi_match": {"query": node.text, "fields": fields, "type": "bool_prefix"}
        }
        # One word has no shingles: the plain fields only, or a word clause
        # would match everything (zero terms).
        plain = self._fields(node)
        return _bool(
            must=[*_each_word(" ".join(words[:-1]), plain)["bool"]["must"], last],
            should=[whole],
        )

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Json:
        return {
            "multi_match": {
                "query": node.text,
                "fields": self._fields(node),
                "type": "phrase",
            }
        }

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> Json:
        return {
            "multi_match": {
                "query": node.text,
                "fields": self._fields(node),
                "type": "most_fields",
                "fuzziness": "AUTO" if node.distance is None else node.distance,
            }
        }

    @handles(And)
    def and_(self, node: And) -> Json:
        return _bool(must=[self.compile(child) for child in node.children])

    @handles(Or)
    def or_(self, node: Or) -> Json:
        return {
            "bool": {
                "should": [self.compile(child) for child in node.children],
                "minimum_should_match": 1,
            }
        }

    @handles(Not)
    def not_(self, node: Not) -> Json:
        return _bool(must_not=[self.compile(node.child)])


def build_body(
    index: type["Index"],
    spec: "SearchSpec",
    *,
    native_pinned: bool = False,
    family: str = "elasticsearch",
    models: Mapping[str, str] | None = None,
) -> Json:
    """The search request body for a spec, before ``native()`` hooks.

    ``models`` are the engine's embedding models by vector field, for
    ``nearest_text()`` queries the engine embeds (OpenSearch).
    """
    filters = FilterCompiler(index)
    compiled_filters = [filters.compile(node) for node in spec.filters]
    compiler = TextCompiler(
        index.searchable_fields(),
        _autocomplete_names(index),
        native_pinned,
        family,
        compiled_filters,
        models or {},
    )
    native_hybrid = isinstance(spec.query, Hybrid)
    text = None
    if isinstance(spec.query, Hybrid):
        # OpenSearch's hybrid query: top-level, filters inside each side.
        query: Json = {
            "hybrid": {
                "queries": [
                    _bool(
                        must=[compiler.compile(spec.query.text)],
                        filter=compiled_filters,
                    ),
                    compiler.compile(spec.query.vector),
                ],
                "pagination_depth": min(10_000, spec.page * spec.page_size),
            }
        }
    else:
        text = compiler.compile(spec.query) if spec.query is not None else None
        query = _bool(must=[text] if text is not None else [], filter=compiled_filters)
    body: Json = {
        "query": query,
        "from": (spec.page - 1) * spec.page_size,
        "size": spec.page_size,
        "track_total_hits": True,
        "track_scores": text is not None or native_hybrid,
    }
    if isinstance(spec.query, Hybrid):
        ratio = spec.query.semantic_ratio
        # Scores normalised per side, then mixed by semantic_ratio, in a
        # search pipeline that comes with the request.
        body["search_pipeline"] = {
            "phase_results_processors": [
                {
                    "normalization-processor": {
                        "normalization": {"technique": "min_max"},
                        "combination": {
                            "technique": "arithmetic_mean",
                            "parameters": {"weights": [1 - ratio, ratio]},
                        },
                    }
                }
            ]
        }
    if spec.boosts:
        # score x (1 + sum of boosts); without text, just 1 + sum of boosts.
        body["query"] = {
            "function_score": {
                "query": body["query"],
                "functions": [{"weight": 1}, *(_boost(boost) for boost in spec.boosts)],
                "score_mode": "sum",
                "boost_mode": "multiply" if text is not None else "replace",
            }
        }
        body["track_scores"] = True
    selections = {
        facet.field: filters.compile(AnyOf(facet.field, facet.selected))
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.selected
    }
    if selections:
        # post_filter narrows hits without narrowing the aggregations, which
        # each apply the selections they should see themselves.
        body["post_filter"] = _bool(filter=list(selections.values()))
    if spec.collapse is not None:
        body["collapse"] = {"field": spec.collapse}
        # The group count, within the facet selections like the hits.
        body.setdefault("aggs", {})["sift_groups"] = {
            "filter": _bool(filter=list(selections.values())),
            "aggs": {"count": {"cardinality": {"field": spec.collapse}}},
        }
    if spec.facets:
        body.setdefault("aggs", {})
        body["aggs"] |= {
            f"facet_{facet.field}": _aggregation(index, facet, selections)
            for facet in spec.facets
        }
    sort = [
        {"_score": {"order": "desc" if item.descending else "asc"}}
        if item.field == SCORE
        else {
            "_geo_distance": {
                item.field: {"lat": item.origin[0], "lon": item.origin[1]},
                "order": "desc" if item.descending else "asc",
                "unit": "km",
            }
        }
        if item.origin is not None
        else {
            item.field: {
                "order": "desc" if item.descending else "asc",
                "missing": "_last",
            }
        }
        for item in spec.sort
    ]
    if not sort and by_score(spec):
        sort = [{"_score": {"order": "desc"}}]
    if not native_hybrid:
        body["sort"] = [*sort, {ID_FIELD: {"order": "asc"}}]
    if spec.after is not None:
        body["search_after"] = list(spec.after)
        body["from"] = 0
    if spec.fields is not None:
        # A natively filled variant isn't in _source: its field's value is.
        natives = native_variants(index)
        wanted = dict.fromkeys(natives.get(name, name) for name in spec.fields)
        body["_source"] = {"includes": [*wanted, ID_FIELD]}
    if spec.highlight:
        body["highlight"] = {
            "pre_tags": [highlight.START],
            "post_tags": [highlight.END],
            "number_of_fragments": 0,
            "fields": {
                name: _highlight_field(index, spec, name) for name in spec.highlight
            },
        }
    return body


def _boost(boost: Boost) -> Json:
    if boost.half_life is None:
        return {
            "field_value_factor": {
                "field": boost.field,
                "modifier": "ln1p",
                "missing": 0,
            },
            "weight": boost.weight,
        }
    return {
        "exp": {
            boost.field: {
                "origin": "now",
                "scale": f"{max(1, round(boost.half_life))}s",
                "decay": 0.5,
            }
        },
        "weight": boost.weight,
    }


def _highlight_field(index: type["Index"], spec: "SearchSpec", name: str) -> Json:
    """Per-field highlight settings.

    Autocomplete's prefixes are matched on a search_as_you_type field's hidden
    ``_index_prefix`` subfield, so highlighting must consider it too. Only for
    autocomplete searches: for normal ones it would mark words that merely
    start with a search term.
    """
    autocompleting = spec.query is not None and any(
        isinstance(node, Autocomplete) for node in spec.query.walk()
    )
    if autocompleting and name in _autocomplete_names(index):
        return {"matched_fields": [name, f"{name}._index_prefix"]}
    return {}


def expired_snapshot() -> InvalidCursor:
    return InvalidCursor(
        "This cursor's snapshot has expired; start again from the first page "
        "(or keep it open longer with snapshot(keep_alive=...))."
    )


def word_prefix_pattern(prefix: str) -> str:
    """A Lucene regular expression for values with a word starting with
    ``prefix``, ignoring case (``include`` patterns have no flag for it)."""

    def char(c: str) -> str:
        if c.lower() != c.upper():
            return f"[{c.lower()}{c.upper()}]"
        return c if c.isalnum() else "\\" + c

    return "(.*[^a-zA-Z0-9])?" + "".join(map(char, prefix)) + ".*"


def _aggregation(
    index: type["Index"], facet: Facet, selections: dict[str, Json]
) -> Json:
    element = _element(index.get_field(facet.field))
    own_excluded = isinstance(facet, TermsFacet) and facet.multi
    active = [
        selection
        for name, selection in selections.items()
        if not (own_excluded and name == facet.field)
    ]
    inner: Json = {}
    if isinstance(facet, TermsFacet):
        terms: Json = {
            "field": facet.field,
            "size": facet.size,
            "order": [{"_count": "desc"}, {"_key": "asc"}],
        }
        if element.type_name == "date":
            terms["format"] = "yyyy-MM-dd"
        inner["values"] = {"terms": terms}
        if facet.selected:
            inner["selected"] = {
                "filters": {
                    "filters": {
                        str(position): {"term": {facet.field: element.to_json(value)}}
                        for position, value in enumerate(facet.selected)
                    }
                }
            }
    elif isinstance(facet, RangeFacet):
        ranges = []
        for n, (lower, upper) in enumerate(facet.ranges):
            bounds: Json = {"key": f"r{n}"}
            if lower is not None:
                bounds["from"] = element.to_json(lower)
            if upper is not None:
                bounds["to"] = element.to_json(upper)
            ranges.append(bounds)
        inner["values"] = {
            "range": {"field": facet.field, "ranges": ranges, "keyed": True}
        }
    elif isinstance(facet, HistogramFacet):
        if isinstance(facet.interval, CalendarInterval):
            inner["values"] = {
                "date_histogram": {
                    "field": facet.field,
                    "calendar_interval": facet.interval.value,
                    "min_doc_count": 1,
                    "format": "yyyy-MM-dd",
                }
            }
        else:
            inner["values"] = {
                "histogram": {
                    "field": facet.field,
                    "interval": facet.interval,
                    "min_doc_count": 1,
                }
            }
    if isinstance(facet, StatsFacet) or (isinstance(facet, RangeFacet) and facet.stats):
        stats: Json = {"field": facet.field}
        if element.type_name in _STAT_FORMATS:
            stats["format"] = _STAT_FORMATS[element.type_name]
        inner["stats"] = {"stats": stats}
    return {"filter": _bool(filter=active), "aggs": inner}


def parse_response[I: "Index"](
    index: type[I], spec: "SearchSpec", body: Json
) -> "Results[I]":
    natives = native_variants(index)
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
                    for part in highlight.fragments(fragment, spec.snippets)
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


def _stat(element: Field[Any], stats: Json, key: str) -> Any:
    if stats.get(key) is None:
        return None
    if element.type_name in _STAT_FORMATS:
        return element.from_json(stats[f"{key}_as_string"])
    if element.type_name == "integer":
        return int(stats[key])
    return (
        element.decode(str(stats[key]))
        if element.type_name == "decimal"
        else stats[key]
    )


def _facet_result(index: type["Index"], facet: Facet, aggregation: Json) -> FacetResult:
    element = _element(index.get_field(facet.field))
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


class ESFamilyRebuild(Rebuild):
    """Fill a fresh physical index, then move the alias to it atomically.

    A second alias, ``<alias>--rebuilding``, marks the new index while the
    rebuild runs, so every process's writes reach it too.
    """

    def __init__(self, backend: "ESFamilyBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.marker = rebuild_marker(self.alias)
        for stale in backend.alias_indices(self.marker):
            backend.delete_index(stale)  # left by an interrupted rebuild
        self.target = backend.create_physical_index(index)
        backend.put_alias(self.target, self.marker)
        backend.note_rebuild(index, self.target)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.bulk_index(self.target, self.index, list(docs))

    def promote(self) -> None:
        backend = self.backend
        backend.refresh(self.target)
        previous = backend.alias_indices(self.alias)
        backend.update_aliases(
            [
                *(
                    {"remove": {"index": name, "alias": self.alias}}
                    for name in previous
                ),
                {"remove": {"index": self.target, "alias": self.marker}},
                {"add": {"index": self.target, "alias": self.alias}},
            ]
        )
        for name in previous:
            backend.delete_index(name)
        backend.note_rebuild(self.index, None)

    def abort(self) -> None:
        self.backend.delete_index(self.target)
        self.backend.note_rebuild(self.index, None)


def rebuild_marker(alias: str) -> str:
    return f"{alias}--rebuilding"


class ESFamilyBackend(BaseBackend):
    """Backend logic shared by Elasticsearch and OpenSearch.

    Subclasses implement the client calls (the methods raising
    ``NotImplementedError`` below) and ``request_object``/``request_body``,
    which convert between the body and the DSL object native hooks receive.

    ``OPTIONS``: ``hosts`` (default ``["http://localhost:9200"]``),
    ``index_prefix``, ``index_settings`` (e.g. ``{"number_of_replicas": 1}``)
    and ``client``: extra keyword arguments for the client (auth, TLS, ...).
    """

    node_families = frozenset({"esfamily"})
    native_pinned: ClassVar[bool] = False
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_LANGUAGE,
                Feature.ANALYZERS,
                Feature.NATIVE_VARIANTS,
                Feature.PINNED,
                Feature.TEXT_FUZZY,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO,
                Feature.RANKING_BOOST,
                Feature.COLLAPSE,
                Feature.SUGGEST,
                Feature.ANALYZE,
                Feature.MORE_LIKE_THIS,
                Feature.FACET_TERMS,
                Feature.FACET_SEARCH,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.CURSOR_PAGINATION,
                Feature.SNAPSHOT,
                Feature.CURSOR_BY_RELEVANCE,
                Feature.VECTOR_SEARCH,
            }
        ),
        write_visibility=WriteVisibility.REFRESH,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        hosts = self.options.get("hosts", ["http://localhost:9200"])
        self.hosts: list[str] = [hosts] if isinstance(hosts, str) else list(hosts)
        self.client_options: dict[str, Any] = dict(self.options.get("client", {}))
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.index_settings: Json = dict(self.options.get("index_settings", {}))
        # Engines refuse from + size beyond index.max_result_window (10,000
        # unless raised in index_settings); fail early with a clear error.
        window = self.index_settings.get("max_result_window", 10_000)
        self.features = replace(
            type(self).features, limits=Limits(max_total_hits=int(window))
        )

    def alias_name(self, index: type["Index"]) -> str:
        name = (self.index_prefix + index._meta.name).lower()
        return _INVALID_NAME.sub("_", name).lstrip("-_+")

    def create_physical_index(self, index: type["Index"]) -> str:
        name = f"{self.alias_name(index)}-{uuid.uuid4().hex[:8]}"
        self.create_index(name, self.mapping_for(index), self.settings_for(index))
        return name

    def mapping_for(self, index: type["Index"]) -> Json:
        return mapping_for(index, self.family)

    def source_for(self, index: type["Index"], doc: Document) -> Json:
        return source_for(index, doc)

    def embedding_models(self, index: type["Index"]) -> dict[str, str]:
        """Model ids by vector field, for fields the engine embeds; finding
        them may ask the engine (once), unlike ``engine_embedded()``."""
        return {}

    def settings_for(self, index: type["Index"]) -> Json:
        """Index settings: ``index_settings``, plus what the index's fields need.

        Analysis the fields define with DSL objects is merged in; settings
        written in ``index_settings["analysis"]`` win on conflicts.
        """
        settings = dict(self.index_settings)
        analysis = analysis_for(index, self.family)
        if analysis:
            settings["analysis"] = _merge(analysis, settings.get("analysis", {}))
        return settings

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        if not self.alias_exists(alias):
            self.put_alias(self.create_physical_index(index), alias)
        else:
            self.put_mapping(alias, self.mapping_for(index))

    def bulk_index(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        self.bulk(
            [
                {
                    "_index": target,
                    "_id": doc.id,
                    "_source": self.source_for(index, doc),
                }
                for doc in docs
            ],
            raise_on_error=True,
        )
        return WriteResult(
            self.alias, len(docs), waiter=lambda timeout: self.refresh(target)
        )

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return self.bulk_index(self.alias_name(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return self.delete_in(self.alias_name(index), ids)

    def delete_in(self, target: str, ids: list[str]) -> WriteResult:
        deleted = self.bulk(
            [{"_op_type": "delete", "_index": target, "_id": doc_id} for doc_id in ids],
            raise_on_error=False,
        )
        return WriteResult(
            self.alias, deleted, waiter=lambda timeout: self.refresh(target)
        )

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        targets = self.alias_indices(rebuild_marker(self.alias_name(index)))
        return targets[0] if targets else None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.bulk_index(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self.delete_in(target, ids)

    def _clear(self, index: type["Index"]) -> WriteResult:
        return WriteResult(self.alias, self.delete_all(self.alias_name(index)))

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return ESFamilyRebuild(self, index)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        return self.analyze_text(
            self.alias_name(index), concrete_name(index, field), text
        )

    def _explain(self, analyzer: Analyzer, text: str, searching: bool) -> list[Stage]:
        request = analysis.elasticsearch_explain_request(
            analyzer, text[:MAX_ANALYZE_TEXT], searching=searching
        )
        return analysis.elasticsearch_stages(
            analyzer, self.explain_request(request), searching=searching
        )

    def explain_request(self, body: Json) -> Json:
        raise NotImplementedError

    def analyze_text(self, alias: str, field: str, text: str) -> list[str]:
        raise NotImplementedError

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Near words from the term suggester, plus how many documents match
        each typed word as is (so indexed words are kept), in one request."""
        text_fields = [
            name for name in fields if isinstance(index.get_field(name), TextField)
        ]
        body: Json = {
            "size": 0,
            "suggest": {
                "text": " ".join(words),
                **{
                    f"f{n}": {
                        "term": {
                            "field": concrete_name(index, name),
                            "suggest_mode": "always",
                            "max_edits": 2,
                            "size": 10,
                        }
                    }
                    for n, name in enumerate(text_fields)
                },
            },
            "aggs": {
                "exact": {
                    "filters": {
                        "filters": {
                            word: {"multi_match": {"query": word, "fields": fields}}
                            for word in words
                        }
                    }
                }
            },
        }
        response = self.search(self.alias_name(index), body)
        found: dict[str, dict[str, int]] = {word: {} for word in words}
        for entries in (response.get("suggest") or {}).values():
            for entry in entries:
                options = found.setdefault(entry["text"], {})
                for option in entry["options"]:
                    options[option["text"]] = max(
                        options.get(option["text"], 0), option["freq"]
                    )
        exact = response["aggregations"]["exact"]["buckets"]
        for word in words:
            if exact.get(word, {}).get("doc_count"):
                found[word][word] = exact[word]["doc_count"]
        return found

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The final request body: ``build_body`` passed through ``native()`` hooks."""
        body = build_body(
            index,
            spec,
            native_pinned=self.native_pinned,
            family=self.family,
            models=self.embedding_models(index) if find_text(spec.query) else None,
        )
        if not spec.native:
            return body
        request = self.request_object(body)
        for hook in spec.native:
            request = hook(request) or request
        return self.request_body(request)

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """A terms aggregation limited by an ``include`` pattern."""
        if _element(index.get_field(field)).type_name not in TEXT_TYPES:
            return super()._facet_values(index, spec, field, prefix, size)
        # The pattern counts any non-ASCII-alphanumeric as a word boundary;
        # value_matches() drops the few extra values that lets through.
        wanted = min(FACET_SCAN, size * 4)
        scan = replace(spec, facets=(TermsFacet(field, size=wanted),))
        body = self.request(index, scan)
        terms = body["aggs"][f"facet_{field}"]["aggs"]["values"]["terms"]
        terms["include"] = word_prefix_pattern(prefix)
        response = self.search(self.alias_name(index), body)
        buckets = parse_response(index, scan, response).facets[field].buckets
        return [b for b in buckets if value_matches(b.value, prefix)][:size]

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        if spec.snapshot is not None:
            spec, body = self._snapshot_request(index, spec, self.open_snapshot)
            return self._snapshot_results(index, spec, self.search_snapshot(body))
        body = self.search(self.alias_name(index), self.request(index, spec))
        return parse_response(index, spec, body)

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        if spec.snapshot is not None:
            spec, body = await asyncio.to_thread(
                self._snapshot_request, index, spec, self.open_snapshot
            )
            response = await self.asearch_snapshot(body)
            return self._snapshot_results(index, spec, response)
        if find_text(spec.query):
            # Text the engine embeds needs its model's id, which may be looked
            # up on the engine the first time; keep that off the loop.
            request = await asyncio.to_thread(self.request, index, spec)
        else:
            request = self.request(index, spec)
        body = await self.asearch(self.alias_name(index), request)
        return parse_response(index, spec, body)

    def _snapshot_request(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        open_snapshot: Callable[[str, str], str],
    ) -> tuple["SearchSpec", Json]:
        """The request over a point in time: the one in the cursor, or a new one."""
        snapshot = spec.snapshot
        assert snapshot is not None
        keep_alive = f"{snapshot.keep_alive}s"
        pit = snapshot.id or open_snapshot(self.alias_name(index), keep_alive)
        spec = replace(spec, snapshot=replace(snapshot, id=pit))
        body = self.request(index, spec)
        # A point-in-time search names no index: the point in time does.
        body["pit"] = {"id": pit, "keep_alive": keep_alive}
        return spec, body

    def _snapshot_results[I: "Index"](
        self, index: type[I], spec: "SearchSpec", response: Json
    ) -> "Results[I]":
        snapshot = spec.snapshot
        assert snapshot is not None
        if response.get("pit_id") and response["pit_id"] != snapshot.id:
            # The engine may hand out a new id; later pages must use it.
            spec = replace(spec, snapshot=replace(snapshot, id=response["pit_id"]))
        results = parse_response(index, spec, response)
        # Elasticsearch appends an implicit _shard_doc tiebreaker to the sort
        # values; sift_id already makes the order exact, so cursors leave it.
        width = len(spec.sort or ((SCORE,) if by_score(spec) else ())) + 1
        hits = tuple(
            replace(hit, sort_key=tuple(hit.sort_key[:width]))
            if hit.sort_key is not None and len(hit.sort_key) > width
            else hit
            for hit in results.hits
        )
        return replace(results, hits=hits)

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        raise NotImplementedError

    def search_snapshot(self, body: Json) -> Json:
        raise NotImplementedError

    async def asearch_snapshot(self, body: Json) -> Json:
        raise NotImplementedError

    def request_object(self, body: Json) -> Any:
        raise NotImplementedError

    def request_body(self, request: Any) -> Json:
        raise NotImplementedError

    def create_index(self, name: str, mapping: Json, settings: Json) -> None:
        raise NotImplementedError

    def alias_exists(self, alias: str) -> bool:
        raise NotImplementedError

    def alias_indices(self, alias: str) -> list[str]:
        """Physical indexes behind ``alias``; empty if it doesn't exist."""
        raise NotImplementedError

    def put_alias(self, index: str, alias: str) -> None:
        raise NotImplementedError

    def put_mapping(self, alias: str, mapping: Json) -> None:
        """Add fields; raise ``ConfigurationError`` for incompatible changes."""
        raise NotImplementedError

    def update_aliases(self, actions: list[Json]) -> None:
        raise NotImplementedError

    def delete_index(self, name: str) -> None:
        raise NotImplementedError

    def refresh(self, name: str) -> None:
        raise NotImplementedError

    def bulk(self, actions: list[Json], *, raise_on_error: bool) -> int:
        """Run bulk actions; return how many succeeded."""
        raise NotImplementedError

    def delete_all(self, alias: str) -> int:
        """Delete every document (refreshing); return how many were deleted."""
        raise NotImplementedError

    def search(self, alias: str, body: Json) -> Json:
        raise NotImplementedError

    async def asearch(self, alias: str, body: Json) -> Json:
        raise NotImplementedError
