"""Apache Solr 9 backend, in SolrCloud mode (``pip install py-sift[solr]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.solr.SolrBackend",
            "OPTIONS": {"url": "http://localhost:8983/solr", "index_prefix": "myproject-"},
        },
    }

Each index is a collection behind an alias (``<prefix><name>``), so rebuilds
fill a new collection and swap the alias. sift manages the collection's
fields through the Schema API, on the ``_default`` configset unless
``configset`` names another; requests use the JSON Request API, with the
JSON Query DSL for queries and filters and JSON Facets for facets.

Documents are kept whole, as JSON, in a stored-only ``sift_source`` field;
the typed fields beside it are for searching, filtering, faceting and
sorting. Field names with dots (``author.name``) become ``author__name``.
"""

import json
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx

from sift.backends.base import highlight, variants
from sift.backends.base.base import BaseBackend, Issue, Level, Rebuild, WriteResult
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.features import Feature, Features, WriteVisibility
from sift.backends.base.histograms import edge, numeric_buckets
from sift.backends.base.loops import PerLoop
from sift.backends.base.pinning import PINNED_SCORE
from sift.exceptions import (
    ConfigurationError,
    InvalidCursor,
    SiftError,
    UnsupportedFeature,
)
from sift.query import stopwords, synonyms, syntax
from sift.query.facets import (
    Bucket,
    CalendarInterval,
    FacetResult,
    HistogramFacet,
    RangeFacet,
    Stats,
    StatsFacet,
    TermsFacet,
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
    Match,
    Nearest,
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
    Within,
)
from sift.query.ranking import Boost
from sift.query.sorting import SCORE, by_score
from sift.results import FacetResults, Hit, Results
from sift.schema.fields import Field, GeoPointField, ListField, TextField, VectorField
from sift.schema.index import Document
from sift.schema.objects import ElementsField, NestedField
from sift.text import analysis, languages

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Json = dict[str, Any]

SOURCE_FIELD = "sift_source"
POLYGON_PREFIX = "sift_poly_"
SELECTION_TAG = "sel_"
COLLAPSE_TAG = "sift_collapse"
ID_SEPARATOR = "\x00"
"""Splits ids for the terms parser; ids containing it are refused."""
SPELLING_TERMS = 2000
"""Indexed words "did you mean" looks through per field, most frequent first."""
_INVALID_NAME = re.compile(r"[^A-Za-z0-9_.-]")
# Characters with a meaning in Solr's standard query syntax.
_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')

TEXT_TYPE = "sift_text"
MANAGED = "sift"
"""The managed stopword and synonym lists, one each per collection."""

_TYPES = {
    "text": TEXT_TYPE,
    "keyword": "string",
    "integer": "plong",
    "float": "pdouble",
    "decimal": "pdouble",
    "boolean": "boolean",
    "date": "pdate",
    "datetime": "pdate",
    "geo_point": "location",
}
_VECTOR_SIMILARITY = {
    Similarity.COSINE: "cosine",
    Similarity.DOT_PRODUCT: "dot_product",
    Similarity.L2: "euclidean",
}
_CALENDAR_GAPS = {
    CalendarInterval.DAY: "+1DAY",
    CalendarInterval.WEEK: "+7DAYS",
    CalendarInterval.MONTH: "+1MONTH",
    CalendarInterval.YEAR: "+1YEAR",
}


def quote_path(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="")


def solr_name(name: str) -> str:
    """The Solr field for a sift field: sub-fields' dots become ``__``."""
    return name.replace(".", "__")


def element(declared: Field[Any]) -> Field[Any]:
    return declared.inner if isinstance(declared, ListField) else declared


def escape(text: str) -> str:
    """``text`` as literal words in Solr's query syntax."""
    return _SPECIAL.sub(r"\\\1", text)


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def solr_value(declared: Field[Any], value: Any) -> Any:
    """A value as Solr indexes it (and as filters compare it)."""
    inner = element(declared)
    encoded = inner.to_json(value)
    if encoded is None:
        return None
    kind = inner.type_name
    if kind == "date":
        return f"{encoded}T00:00:00Z"
    if kind == "datetime":
        return (
            encoded.replace("+00:00", "Z")
            if encoded.endswith("+00:00")
            else (encoded if encoded.endswith("Z") else f"{encoded}Z")
        )
    if kind == "decimal":
        return float(encoded)
    if kind == "geo_point":
        return f"{value.lat},{value.lon}"
    return encoded


def from_solr(declared: Field[Any], value: Any) -> Any:
    """A value Solr returns (facet keys, stats, sort values) as sift's."""
    inner = element(declared)
    kind = inner.type_name
    if value is None:
        return None
    if kind == "date":
        return inner.from_json(str(value)[:10])
    if kind == "datetime":
        return inner.from_json(str(value).replace("Z", "+00:00"))
    if kind == "decimal":
        return inner.from_json(str(value))
    if kind == "integer":
        return int(value)
    if kind == "boolean":
        return value if isinstance(value, bool) else str(value) == "true"
    return value


def to_solr(index: type["Index"], doc: Document) -> Json:
    # Variants Solr fills itself (copyField) are left out, in sift_source too.
    natives = variants.native_variants(index)
    body: Json = {
        "id": doc.id,
        SOURCE_FIELD: json.dumps(variants.without(index.to_json(doc.data), natives)),
    }
    for name, nested in nested_fields(index).items():
        elements = doc.data.get(name) or []
        if elements:
            # One child document per element, for match() (block join).
            body[name] = [
                {
                    "id": f"{doc.id}!{name}!{position}",
                    **{
                        element_field(name, attr): solr_value(sub, item[attr])
                        if not isinstance(item[attr], list)
                        else [solr_value(sub, value) for value in item[attr]]
                        for attr, sub in nested.schema._fields.items()
                        if item.get(attr) is not None
                    },
                }
                for position, item in enumerate(elements)
            ]
    for name, declared in index.get_fields().items():
        if isinstance(declared, ElementsField):
            continue  # kept in sift_source; its sub-fields are indexed
        if name in natives:
            continue  # copied from its source by Solr (copy_fields_for)
        value = doc.data.get(name)
        if value is None or value == []:
            continue
        if isinstance(declared, VectorField):
            if isinstance(value, str):
                raise ConfigurationError(
                    f"{index._meta.name}.{name} has text but no Python embedder; "
                    "Solr doesn't embed text itself."
                )
            body[solr_name(name)] = list(value)
            continue
        if isinstance(declared, ListField):
            body[solr_name(name)] = [solr_value(declared, item) for item in value]
        else:
            body[solr_name(name)] = solr_value(declared, value)
        if isinstance(declared, GeoPointField):
            body[POLYGON_PREFIX + name] = f"{value.lat},{value.lon}"
    return body


NEST_PATH = "_nest_path_"
ROOTS = f"*:* -{NEST_PATH}:*"
"""Top-level documents: nested elements are indexed as child documents."""


def element_field(path: str, attr: str) -> str:
    """The child document field for sub-field ``attr`` of nested field ``path``."""
    return f"sift_el_{solr_name(path)}__{attr}"


def nested_fields(index: type["Index"]) -> dict[str, NestedField[Any]]:
    return {
        name: composite
        for name, composite in index._objects.items()
        if isinstance(composite, NestedField)
    }


def vector_type(declared: VectorField) -> str:
    return f"sift_knn_{declared.dims}_{_VECTOR_SIMILARITY[declared.similarity]}"


def schema_for(index: type["Index"]) -> tuple[list[Json], list[Json]]:
    """Field types and fields an index needs, as Schema API definitions."""
    types: dict[str, Json] = {
        TEXT_TYPE: {
            "name": TEXT_TYPE,
            "class": "solr.TextField",
            "positionIncrementGap": "100",
            "indexAnalyzer": {
                "tokenizer": {"class": "solr.StandardTokenizerFactory"},
                "filters": [{"class": "solr.LowerCaseFilterFactory"}],
            },
            # Stopwords and synonyms apply to queries, from managed lists
            # sift keeps up to date (set_stopwords, set_synonyms).
            "queryAnalyzer": {
                "tokenizer": {"class": "solr.StandardTokenizerFactory"},
                "filters": [
                    {"class": "solr.LowerCaseFilterFactory"},
                    {"class": "solr.ManagedStopFilterFactory", "managed": MANAGED},
                    {
                        "class": "solr.ManagedSynonymGraphFilterFactory",
                        "managed": MANAGED,
                    },
                ],
            },
        },
        "sift_geo3d": {
            "name": "sift_geo3d",
            "class": "solr.SpatialRecursivePrefixTreeFieldType",
            # Geo3D handles polygons without JTS.
            "spatialContextFactory": "Geo3D",
            "planetModel": "WGS84",
            "distanceUnits": "kilometers",
            "prefixTree": "s2",
        },
    }
    fields: list[Json] = [
        {
            "name": SOURCE_FIELD,
            "type": "string",
            "indexed": False,
            "stored": True,
            "docValues": False,
        }
    ]
    for name, nested in nested_fields(index).items():
        # The child documents' relation: declared, or Solr guesses a field
        # on the first add. That schema change reaches the core through
        # ZooKeeper without its managed stopwords, and every edismax query
        # after the next would parse to nothing.
        fields.append(
            {
                "name": name,
                "type": "string",
                "indexed": False,
                "stored": False,
                "docValues": False,
                "multiValued": True,
            }
        )
        for attr, sub in nested.schema._fields.items():
            fields.append(
                {
                    "name": element_field(name, attr),
                    "type": _TYPES[element(sub).type_name],
                    "stored": False,
                    "multiValued": isinstance(sub, ListField),
                    "docValues": element(sub).type_name != "text",
                }
            )
    for name, declared in index.get_fields().items():
        if isinstance(declared, ElementsField):
            continue
        many = isinstance(declared, ListField)
        if isinstance(declared, VectorField):
            kind = vector_type(declared)
            types[kind] = {
                "name": kind,
                "class": "solr.DenseVectorField",
                "vectorDimension": declared.dims,
                "similarityFunction": _VECTOR_SIMILARITY[declared.similarity],
            }
            fields.append({"name": solr_name(name), "type": kind, "stored": False})
            continue
        inner = element(declared)
        language = languages.get(inner.language) if inner.type_name == "text" else None
        field_type = _TYPES[inner.type_name]
        if inner.type_name == "text" and inner.analyzer is not None:
            # A configured analyzer: a field type of its own, with sift's
            # managed stopwords and synonyms applied to searches.
            definition = analysis.solr_field_type(inner.analyzer, managed=MANAGED)
            types[definition["name"]] = definition
            field_type = definition["name"]
        elif language and language.solr:
            # The configset's type for the language (text_nl, ...): it
            # stems, without sift's managed synonyms and stopwords.
            field_type = language.solr
        spec: Json = {
            "name": solr_name(name),
            "type": field_type,
            "stored": False,
            "multiValued": many,
        }
        if inner.type_name != "text":
            spec["docValues"] = True
            spec["sortMissingLast"] = True
        else:
            # Highlighting needs the text stored.
            spec["stored"] = True
        spec.update(declared.options.get("solr", {}))
        fields.append(spec)
        if isinstance(declared, GeoPointField):
            fields.append(
                {"name": POLYGON_PREFIX + name, "type": "sift_geo3d", "stored": False}
            )
    return list(types.values()), fields


def copy_fields_for(index: type["Index"]) -> list[Json]:
    """The ``copyField`` rules that fill variants from their source
    (``sift.backends.base.variants``), as Schema API definitions."""
    return [
        {"source": solr_name(source), "dest": solr_name(name)}
        for name, source in variants.native_variants(index).items()
    ]


class FilterCompiler(Compiler[Json]):
    """Filter nodes as JSON Query DSL objects."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def name(self, field: str) -> str:
        return solr_name(field)

    @handles(Within)
    def within(self, node: Within) -> Json:
        # Block join: parents with a child element matching the condition.
        child = ElementFilterCompiler(self.index, node.path).compile(node.child)
        path = {"field": {"f": NEST_PATH, "query": f"/{node.path}"}}
        return {
            "parent": {
                "which": ROOTS,
                "query": {"bool": {"must": [path, child]}},
            }
        }

    def _value(self, name: str, value: Any) -> Any:
        return solr_value(self.index.get_field(name), value)

    def _bound(self, name: str, value: Any) -> str:
        encoded = self._value(name, value)
        return quoted(str(encoded)) if isinstance(encoded, str) else repr(encoded)

    @handles(And)
    def and_(self, node: And) -> Json:
        return {"bool": {"must": [self.compile(child) for child in node.children]}}

    @handles(Or)
    def or_(self, node: Or) -> Json:
        return {"bool": {"should": [self.compile(child) for child in node.children]}}

    @handles(Not)
    def not_(self, node: Not) -> Json:
        return {"bool": {"must": [MATCH_ALL], "must_not": [self.compile(node.child)]}}

    @handles(Compare)
    def compare(self, node: Compare) -> Json:
        field = self.name(node.field)
        if node.op is Comparison.EQ:
            return {
                "term": {"f": field, "query": str(self._value(node.field, node.value))}
            }
        if node.op is Comparison.NE:
            # Missing values count as "not equal", as in the search engines.
            return self.not_(Not(Compare(node.field, Comparison.EQ, node.value)))
        bound = self._bound(node.field, node.value)
        query = {
            Comparison.GT: f"{field}:{{{bound} TO *]",
            Comparison.GTE: f"{field}:[{bound} TO *]",
            Comparison.LT: f"{field}:[* TO {bound}}}",
            Comparison.LTE: f"{field}:[* TO {bound}]",
        }[node.op]
        return {"lucene": {"query": query}}

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Json:
        if not node.values:
            return MATCH_NONE
        return {
            "bool": {
                "should": [
                    self.compare(Compare(node.field, Comparison.EQ, value))
                    for value in node.values
                ]
            }
        }

    @handles(Range)
    def range(self, node: Range) -> Json:
        lower = "*" if node.gte is None else self._bound(node.field, node.gte)
        upper = "*" if node.lte is None else self._bound(node.field, node.lte)
        return {"lucene": {"query": f"{self.name(node.field)}:[{lower} TO {upper}]"}}

    @handles(Exists)
    def exists(self, node: Exists) -> Json:
        return {"lucene": {"query": f"{self.name(node.field)}:[* TO *]"}}

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Json:
        return {"prefix": {"f": self.name(node.field), "query": node.value}}

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Json:
        return {
            "geofilt": {
                "sfield": self.name(node.field),
                "pt": f"{node.lat},{node.lon}",
                "d": node.km,
            }
        }

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> Json:
        field = self.name(node.field)

        def box(left: float, right: float) -> Json:
            query = f"{field}:[{node.bottom},{left} TO {node.top},{right}]"
            return {"lucene": {"query": query}}

        if node.left <= node.right:
            return box(node.left, node.right)
        # Across the 180th meridian: two boxes.
        return {"bool": {"should": [box(node.left, 180), box(-180, node.right)]}}

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> Json:
        points = list(node.points)
        # Geo3D reads a ring's inside on its left: counter-clockwise.
        area = sum(
            (lon2 - lon1) * (lat2 + lat1) for (lat1, lon1), (lat2, lon2) in node.edges()
        )
        if area > 0:
            points.reverse()
        ring = ", ".join(f"{lon!r} {lat!r}" for lat, lon in [*points, points[0]])
        return {
            "field": {
                "f": POLYGON_PREFIX + node.field,
                "query": f"Intersects(POLYGON(({ring})))",
            }
        }

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Json:
        if not node.ids:
            return MATCH_NONE
        if any(ID_SEPARATOR in doc_id for doc_id in node.ids):
            raise UnsupportedFeature(
                "document ids containing NUL characters", backend="solr"
            )
        return {
            "terms": {
                "f": "id",
                "query": ID_SEPARATOR.join(node.ids),
                "separator": ID_SEPARATOR,
            }
        }

    @handles(TextNode)
    def text(self, node: TextNode) -> Json:
        return TextCompiler(self.index).compile(node)


class ElementFilterCompiler(FilterCompiler):
    """Filters on one nested element: its child document's fields."""

    def __init__(self, index: type["Index"], path: str) -> None:
        super().__init__(index)
        self.path = path

    def name(self, field: str) -> str:
        return element_field(self.path, field.removeprefix(f"{self.path}."))


MATCH_ALL: Json = {"lucene": {"query": "*:*"}}
MATCH_NONE: Json = {"lucene": {"query": "-*:*"}}


class TextCompiler(Compiler[Any]):
    """Text nodes as edismax queries, combined with the JSON Query DSL."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _qf(self, fields: tuple[FieldBoost, ...]) -> str:
        chosen = fields or self.index.searchable_fields()
        return " ".join(f"{solr_name(b.field)}^{b.boost:g}" for b in chosen)

    def _edismax(self, query: str, fields: tuple[FieldBoost, ...], op: str) -> Json:
        return {"edismax": {"query": query, "qf": self._qf(fields), "q.op": op}}

    @handles(And)
    def and_(self, node: And) -> Json:
        return {"bool": {"must": [self.compile(child) for child in node.children]}}

    @handles(Or)
    def or_(self, node: Or) -> Json:
        return {"bool": {"should": [self.compile(child) for child in node.children]}}

    @handles(Not)
    def not_(self, node: Not) -> Json:
        return {"bool": {"must": [MATCH_ALL], "must_not": [self.compile(node.child)]}}

    @handles(Match)
    def match(self, node: Match) -> Json:
        op = "AND" if node.operator is Operator.AND else "OR"
        return self._edismax(escape(node.text), node.fields, op)

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Json:
        return self._edismax(quoted(node.text), node.fields, "AND")

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> Json:
        distance = 2 if node.distance is None else min(2, node.distance)
        words = " ".join(f"{escape(word)}~{distance}" for word in node.text.split())
        return self._edismax(words, node.fields, "OR")

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> Json:
        words = node.text.split()
        if not words:
            return MATCH_NONE
        # Every word must match, the last one as a prefix.
        terms = [escape(word) for word in words]
        terms[-1] += "*"
        fields = node.fields or self.index.autocomplete_fields()
        return self._edismax(" ".join(terms), fields, "AND")

    @handles(UserQuery)
    def user_query(self, node: UserQuery) -> Json:
        parsed = syntax.parse(node.text)
        # Every group is required; the items of a group are alternatives.
        groups = []
        for group in parsed.groups:
            parts = [
                quoted(" ".join(item.words))
                if item.phrase
                else "(" + " AND ".join(escape(word) for word in item.words) + ")"
                for item in group
            ]
            if parts:
                groups.append("(" + " OR ".join(parts) + ")")
        query = " AND ".join(groups) or "*:*"
        for item in parsed.excluded:
            words = " ".join(item.words)
            query += f" -{quoted(words) if item.phrase else escape(words)}"
        return self._edismax(query, node.fields, "AND")

    @handles(Everything)
    def everything(self, node: Everything) -> Json:
        return MATCH_ALL

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Json:
        organic = self.compile(node.query)
        # Each pinned id matches on its own with a constant score above any
        # relevance score, decreasing in pin order.
        pins = [
            {"lucene": {"query": f"id:{quoted(doc_id)}^={PINNED_SCORE - n}"}}
            for n, doc_id in enumerate(node.ids)
        ]
        return {"bool": {"should": [organic, *pins]}}

    @handles(Nearest)
    def nearest(self, node: Nearest) -> str:
        vector = ",".join(repr(x) for x in node.vector)
        # A plain string, so the knn parser is the main query: Solr then
        # applies the filters before picking the k nearest.
        return f"{{!knn f={solr_name(node.field)} topK={node.k}}}[{vector}]"


class SolrError(SiftError):
    pass


class SolrRebuild(Rebuild):
    """Fill a fresh collection, then move the alias to it in one call."""

    def __init__(self, backend: "SolrBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.target = backend.create_collection(index)
        backend.create_alias(rebuild_marker(self.alias), self.target)
        backend.note_rebuild(index, self.target)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.add_documents(self.target, self.index, list(docs))

    def promote(self) -> None:
        self.backend.commit(self.target)
        previous = self.backend.alias_target(self.alias)
        self.backend.create_alias(self.alias, self.target)
        self.backend.delete_alias(rebuild_marker(self.alias))
        self.backend.note_rebuild(self.index, None)
        if previous and previous != self.target:
            self.backend.delete_collection(previous)

    def abort(self) -> None:
        self.backend.delete_alias(rebuild_marker(self.alias))
        self.backend.delete_collection(self.target)
        self.backend.note_rebuild(self.index, None)


def rebuild_marker(alias: str) -> str:
    return f"{alias}__rebuilding"


class SolrBackend(BaseBackend):
    """Apache Solr 9+, SolrCloud mode; see the module docs."""

    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_LANGUAGE,
                Feature.ANALYZERS,
                Feature.NATIVE_VARIANTS,
                Feature.USER_SYNTAX,
                Feature.SYNONYMS,
                Feature.STOPWORDS,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_NESTED,
                Feature.FILTER_GEO_POLYGON,
                Feature.SORT_GEO,
                Feature.RANKING_BOOST,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.CURSOR_PAGINATION,
                Feature.CURSOR_BY_RELEVANCE,
                Feature.VECTOR_SEARCH,
                Feature.COLLAPSE,
                Feature.SUGGEST,
                Feature.ANALYZE,
            }
        ),
        emulated=frozenset(
            {
                Feature.PINNED,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_SEARCH,
                Feature.HYBRID_SEARCH,
            }
        ),
        write_visibility=WriteVisibility.REFRESH,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.url: str = str(
            self.options.get("url", "http://localhost:8983/solr")
        ).rstrip("/")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.configset: str = self.options.get("configset", "_default")
        self.num_shards: int = int(self.options.get("num_shards", 1))
        self.replication_factor: int = int(self.options.get("replication_factor", 1))
        self.commit_within: int = int(self.options.get("commit_within", 1000))
        self.client_options: Json = dict(self.options.get("client", {}))
        self.client_options.setdefault("timeout", 30)
        self._client: httpx.Client | None = None
        self._async_clients: PerLoop[httpx.AsyncClient] = PerLoop(
            lambda: httpx.AsyncClient(base_url=self.url, **self.client_options)
        )

    @property
    def client(self) -> httpx.Client:
        """An ``httpx.Client`` on Solr's base URL, for anything sift doesn't cover."""
        if self._client is None:
            self._client = httpx.Client(base_url=self.url, **self.client_options)
        return self._client

    @property
    def async_client(self) -> httpx.AsyncClient:
        return self._async_clients.get()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        # The async client belongs to its event loop; let the next one bind anew.
        self._async_clients.clear()

    def _call(self, method: str, path: str, **kwargs: Any) -> Json:
        response = self.client.request(method, path, **kwargs)
        return self._checked(response)

    @staticmethod
    def _checked(response: httpx.Response) -> Json:
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.is_error or data.get("error"):
            error = data.get("error", {})
            message = error.get("msg") if isinstance(error, dict) else str(error)
            raise SolrError(f"Solr: {message or response.text[:500]}")
        return data

    def _collections(self, **params: Any) -> Json:
        return self._call("GET", "/admin/collections", params={"wt": "json", **params})

    def alias_name(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def aliases(self) -> dict[str, str]:
        return dict(self._collections(action="LISTALIASES").get("aliases", {}))

    def alias_target(self, alias: str) -> str | None:
        return self.aliases().get(alias)

    def create_alias(self, alias: str, collection: str) -> None:
        self._collections(action="CREATEALIAS", name=alias, collections=collection)

    def delete_alias(self, alias: str) -> None:
        if alias in self.aliases():
            self._collections(action="DELETEALIAS", name=alias)

    def _configsets(self, **params: Any) -> Json:
        return self._call("GET", "/admin/configs", params={"wt": "json", **params})

    def delete_collection(self, name: str) -> None:
        listed = self._collections(action="LIST").get("collections", [])
        if name in listed:
            self._collections(action="DELETE", name=name)
        copy = f"{name}.AUTOCREATED"
        if copy in self._configsets(action="LIST").get("configSets", []):
            self._configsets(action="DELETE", name=copy)

    def create_collection(self, index: type["Index"]) -> str:
        """A new collection for ``index``.

        With the ``_default`` configset, SolrCloud gives the collection its
        own copy (``<name>.AUTOCREATED``), so its schema and managed lists
        touch no other collection. A named ``configset`` is used as is, so
        give each index its own.
        """
        name = f"{self.alias_name(index)}__{uuid.uuid4().hex[:8]}"
        configset = (
            {}
            if self.configset == "_default"
            else {"collection.configName": self.configset}
        )
        self._collections(
            action="CREATE",
            name=name,
            numShards=self.num_shards,
            replicationFactor=self.replication_factor,
            **configset,
        )
        # Only sift's fields: no guessed fields for anything else.
        self._call(
            "POST",
            f"/{name}/config",
            json={"set-user-property": {"update.autoCreateFields": "false"}},
        )
        self.apply_schema(name, index)
        self._push_rules(name, index)
        return name

    def apply_schema(self, collection: str, index: type["Index"]) -> None:
        """Add the index's field types and fields; replace changed ones."""
        types, fields = schema_for(index)
        current = self._call("GET", f"/{collection}/schema")["schema"]
        have_types = {spec["name"]: spec for spec in current.get("fieldTypes", [])}
        have_fields = {spec["name"]: spec for spec in current.get("fields", [])}
        commands: Json = {}
        for spec in types:
            have = have_types.get(spec["name"])
            if have is None:
                commands.setdefault("add-field-type", []).append(spec)
        for spec in fields:
            have = have_fields.get(spec["name"])
            if have is None:
                commands.setdefault("add-field", []).append(spec)
            elif any(
                have.get(key, _DEFAULTS.get(key)) != value
                for key, value in spec.items()
            ):
                commands.setdefault("replace-field", []).append(spec)
        # Copy rules into the index's own fields: added when missing, dropped
        # when a variant is no longer filled this way.
        wanted = {(c["source"], c["dest"]) for c in copy_fields_for(index)}
        ours = {spec["name"] for spec in fields}
        have_copies = {
            (c["source"], c["dest"])
            for c in current.get("copyFields", [])
            if c["dest"] in ours
        }
        for source, dest in sorted(have_copies - wanted):
            commands.setdefault("delete-copy-field", []).append(
                {"source": source, "dest": dest}
            )
        for source, dest in sorted(wanted - have_copies):
            commands.setdefault("add-copy-field", []).append(
                {"source": source, "dest": dest}
            )
        if commands:
            self._call("POST", f"/{collection}/schema", json=commands)

    def _push_rules(self, collection: str, index: type["Index"]) -> None:
        self._set_stopwords(collection, stopwords.rules.for_index(index))
        self._set_synonyms(collection, synonyms.rules.for_index(index))
        self._collections(action="RELOAD", name=collection)

    def _set_stopwords(self, collection: str, words: frozenset[str]) -> None:
        path = f"/{collection}/schema/analysis/stopwords/{MANAGED}"
        current = set(self._call("GET", path)["wordSet"]["managedList"])
        for word in current - words:
            self._call("DELETE", f"{path}/{quote_path(word)}")
        if words - current:
            self._call("PUT", path, json=sorted(words - current))

    def _set_synonyms(self, collection: str, rules: Any) -> None:
        path = f"/{collection}/schema/analysis/synonyms/{MANAGED}"
        wanted = synonyms.pairs(rules)
        current = self._call("GET", path)["synonymMappings"]["managedMap"]
        for term in set(current) - set(wanted):
            self._call("DELETE", f"{path}/{quote_path(term)}")
        changed = {
            term: targets
            for term, targets in wanted.items()
            if sorted(current.get(term, [])) != sorted(targets)
        }
        for term in changed.keys() & current.keys():
            # A PUT adds to a term's mapping; replace it instead.
            self._call("DELETE", f"{path}/{quote_path(term)}")
        if changed:
            self._call("PUT", path, json=changed)

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        for collection in self._collections_of(index):
            self._set_stopwords(collection, words)
            self._collections(action="RELOAD", name=collection)

    def set_synonyms(self, index: type["Index"], rules: Any) -> None:
        for collection in self._collections_of(index):
            self._set_synonyms(collection, rules)
            self._collections(action="RELOAD", name=collection)

    def _collections_of(self, index: type["Index"]) -> list[str]:
        """The live collection, and a rebuild's, if one is running."""
        alias = self.alias_name(index)
        names = [self.alias_target(alias), self.alias_target(rebuild_marker(alias))]
        return [name for name in names if name]

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        target = self.alias_target(alias)
        if target is None:
            self.create_alias(alias, self.create_collection(index))
        else:
            self.apply_schema(target, index)
            self._push_rules(target, index)

    def add_documents(
        self, collection: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if docs:
            self._call(
                "POST",
                f"/{collection}/update",
                params={"commitWithin": self.commit_within},
                json=[to_solr(index, doc) for doc in docs],
            )
        return WriteResult(
            self.alias, len(docs), waiter=lambda timeout: self.commit(collection)
        )

    def commit(self, collection: str) -> None:
        """Make writes visible now rather than within ``commit_within``."""
        self._call(
            "POST", f"/{collection}/update", params={"softCommit": "true"}, json={}
        )

    def delete_documents(self, collection: str, ids: list[str]) -> WriteResult:
        if ids:
            self._call(
                "POST",
                f"/{collection}/update",
                params={"commitWithin": self.commit_within},
                json={"delete": ids},
            )
        return WriteResult(
            self.alias, len(ids), waiter=lambda timeout: self.commit(collection)
        )

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return self.add_documents(self.alias_name(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return self.delete_documents(self.alias_name(index), ids)

    def _clear(self, index: type["Index"]) -> WriteResult:
        alias = self.alias_name(index)
        if self.alias_target(alias) is None:
            return WriteResult(self.alias, 0)
        self._call(
            "POST",
            f"/{alias}/update",
            params={"commit": "true"},
            json={"delete": {"query": "*:*"}},
        )
        return WriteResult(self.alias, 0)

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return SolrRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return self.alias_target(rebuild_marker(self.alias_name(index)))

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.add_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self.delete_documents(target, ids)

    def build_body(self, index: type["Index"], spec: "SearchSpec") -> Json:
        filters = FilterCompiler(index)
        filter_list: list[Any] = [filters.compile(node) for node in spec.filters]
        if nested_fields(index):
            # Nested elements are child documents; searches find their parents.
            filter_list.append(ROOTS)
        for facet in spec.facets:
            if isinstance(facet, TermsFacet) and facet.selected:
                selection = filters.compile(AnyOf(facet.field, facet.selected))
                filter_list.append({f"#{SELECTION_TAG}{facet.field}": selection})
        if spec.collapse is not None:
            filter_list.append(
                {f"#{COLLAPSE_TAG}": f"{{!collapse field={solr_name(spec.collapse)}}}"}
            )
        query: Any = (
            TextCompiler(index).compile(spec.query) if spec.query is not None else "*:*"
        )
        if spec.boosts:
            # The score times 1 + the boosts' factors (see sift.query.ranking).
            factors = ",".join(boost_function(boost) for boost in spec.boosts)
            query = {"boost": {"query": query, "b": f"sum(1,{factors})"}}
        body: Json = {
            "query": query,
            "filter": filter_list,
            "offset": (spec.page - 1) * spec.page_size,
            "limit": spec.page_size,
            "fields": ",".join(
                ["id", SOURCE_FIELD, "score", *sort_fields(index, spec)]
            ),
            "sort": ", ".join(sort_clauses(index, spec)),
        }
        if spec.after is not None:
            body["offset"] = 0
        facets: Json = {}
        for facet in spec.facets:
            facets.update(facet_request(index, facet, spec))
        if facets:
            body["facet"] = facets
        params: Json = {}
        if spec.after is not None:
            # Solr's own cursor: it continues after the last hit's sort
            # values, relevance and distance included.
            params["cursorMark"] = spec.after[-1]
        elif spec.page == 1 and spec.collapse is None:
            # Ask for a cursor on first pages, for next_cursor.
            params["cursorMark"] = "*"
        if spec.highlight:
            params.update(
                {
                    "hl": "true",
                    "hl.fl": ",".join(solr_name(name) for name in spec.highlight),
                    "hl.method": "unified",
                    "hl.fragsize": 0,
                    "hl.tag.pre": highlight.START,
                    "hl.tag.post": highlight.END,
                    "hl.requireFieldMatch": "true",
                }
            )
        if params:
            body["params"] = params
        return body

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The JSON Request body a spec becomes, after ``native()`` hooks."""
        body = self.build_body(index, spec)
        for hook in spec.native:
            body = hook(body) or body
        return body

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        path = f"/{self.alias_name(index)}/query"
        response = self.client.post(path, json=self.request(index, spec))
        results = self._results(index, spec, response)
        histograms = self._histogram_request(index, spec, results)
        if histograms is None:
            return results
        response = self.client.post(path, json=histograms)
        return self._with_histograms(index, spec, results, self._checked(response))

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        path = f"/{self.alias_name(index)}/query"
        response = await self.async_client.post(path, json=self.request(index, spec))
        results = self._results(index, spec, response)
        histograms = self._histogram_request(index, spec, results)
        if histograms is None:
            return results
        response = await self.async_client.post(path, json=histograms)
        return self._with_histograms(index, spec, results, self._checked(response))

    def _results[I: "Index"](
        self, index: type[I], spec: "SearchSpec", response: httpx.Response
    ) -> "Results[I]":
        try:
            body = self._checked(response)
        except SolrError as error:
            if spec.after is not None and "cursorMark" in str(error):
                raise InvalidCursor("Solr refused this cursor.") from error
            raise
        return parse_response(index, spec, body)

    def _histogram_request(
        self, index: type["Index"], spec: "SearchSpec", results: "Results[Any]"
    ) -> Json | None:
        """Histograms take a second request: range facets between the min
        and max the first one found (Solr's range facets need both ends).
        None when there are none to count."""
        raw = results.raw.get("facets", {})
        facets: Json = {}
        for facet in spec.facets:
            if not isinstance(facet, HistogramFacet):
                continue
            low = raw.get(f"h_min_{facet.field}")
            high = raw.get(f"h_max_{facet.field}")
            if low is None or high is None:
                continue
            facets[f"facet_{facet.field}"] = histogram_request(
                index, facet, low, high, backend=self.alias
            )
        if not facets:
            return None
        # The facets stay in the spec: their selections filter the counts.
        body = self.build_body(index, replace(spec, page=1, page_size=0, after=None))
        return {**body, "facet": facets, "limit": 0}

    def _with_histograms[I: "Index"](
        self,
        index: type[I],
        spec: "SearchSpec",
        results: "Results[I]",
        response: Json,
    ) -> "Results[I]":
        found = dict(results.facets)
        for facet in spec.facets:
            if isinstance(facet, HistogramFacet):
                raw_facet = response.get("facets", {}).get(f"facet_{facet.field}")
                found[facet.field] = histogram_result(index, facet, raw_facet)
        return replace(results, facets=FacetResults(found))

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        response = self._call(
            "GET",
            f"/{self.alias_name(index)}/analysis/field",
            params={
                "analysis.fieldname": solr_name(field),
                "analysis.fieldvalue": text,
                "wt": "json",
            },
        )
        stages = response["analysis"]["field_names"][solr_name(field)]["index"]
        return [token["text"] for token in stages[-1]]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Indexed words that start like each typed word, with how many
        documents have them, from the terms component in one request.
        Like Elasticsearch's suggester, the first letter is kept."""
        text_fields = [
            solr_name(name)
            for name in fields
            if isinstance(index.get_field(name), TextField)
        ]
        letters = sorted({re.escape(word[0].lower()) for word in words if word})
        if not text_fields or not letters:
            return {}
        response = self._call(
            "GET",
            f"/{self.alias_name(index)}/terms",
            params=[
                *(("terms.fl", field) for field in text_fields),
                ("terms.regex", f"[{''.join(letters)}].*"),
                ("terms.limit", str(SPELLING_TERMS)),
                ("wt", "json"),
            ],
        )
        counts: dict[str, int] = {}
        for listing in response.get("terms", {}).values():
            for term, count in zip(listing[::2], listing[1::2], strict=True):
                counts[str(term)] = counts.get(str(term), 0) + int(count)
        return {
            word: {
                term: count
                for term, count in counts.items()
                if term[:1] == word[:1].lower()
            }
            for word in words
        }

    def _explain(self, analyzer: Any, text: str, searching: bool) -> list[Any]:
        """The steps' tokens, from Solr's field analysis on a scratch
        collection holding the analyzer as a field type."""
        collection = self.analysis_collection()
        definition = analysis.solr_field_type(analyzer)
        definition["name"] = (
            f"sift_preview_{definition['name'].removeprefix('sift_an_')}"
        )
        current = self._call("GET", f"/{collection}/schema/fieldtypes")["fieldTypes"]
        if not any(spec["name"] == definition["name"] for spec in current):
            self._call(
                "POST", f"/{collection}/schema", json={"add-field-type": definition}
            )
        params = {"analysis.fieldtype": definition["name"], "wt": "json"}
        params["analysis.query" if searching else "analysis.fieldvalue"] = text[:2000]
        response = self._call("GET", f"/{collection}/analysis/field", params=params)
        found = response["analysis"]["field_types"][definition["name"]]
        stages = found["query" if searching else "index"]
        return analysis.solr_stages(analyzer, stages, searching=searching)

    def analysis_collection(self) -> str:
        """A collection for analyzer previews, made on first use."""
        name = f"{_INVALID_NAME.sub('_', self.index_prefix)}sift_analysis"
        listed = self._collections(action="LIST").get("collections", [])
        if name not in listed:
            self._collections(
                action="CREATE",
                name=name,
                numShards=1,
                replicationFactor=1,
            )
        return name

    def check(self) -> list[Issue]:
        try:
            self._call("GET", "/admin/info/system", params={"wt": "json"})
        except (httpx.HTTPError, SolrError) as error:
            return [
                Issue(
                    Level.WARNING,
                    f"Solr at {self.url} is unreachable: {error}",
                    id="sift.W010",
                )
            ]
        return []


_DEFAULTS: Json = {
    "stored": True,
    "indexed": True,
    "multiValued": False,
    "docValues": False,
    "sortMissingLast": False,
}


def boost_function(boost: Boost) -> str:
    """``weight * f(value)`` as a Solr function; 0 without a value."""
    field = solr_name(boost.field)
    if boost.half_life is None:
        return f"mul({boost.weight!r},ln(sum(1,max(def({field},0),0))))"
    half_life_ms = boost.half_life * 1000
    decay = f"pow(0.5,div(max(ms(NOW,{field}),0),{half_life_ms!r}))"
    return f"if(exists({field}),mul({boost.weight!r},{decay}),0)"


def sort_names(index: type["Index"], spec: "SearchSpec") -> list[str]:
    return [item.field for item in spec.sort] or ([SCORE] if by_score(spec) else [])


def sort_clauses(index: type["Index"], spec: "SearchSpec") -> list[str]:
    clauses = []
    for item in spec.sort:
        direction = "desc" if item.descending else "asc"
        if item.field == SCORE:
            clauses.append(f"score {direction}")
        elif item.origin is not None:
            lat, lon = item.origin
            clauses.append(
                f"geodist({solr_name(item.field)},{lat!r},{lon!r}) {direction}"
            )
        else:
            clauses.append(f"{solr_name(item.field)} {direction}")
    if not spec.sort and by_score(spec):
        clauses.append("score desc")
    clauses.append("id asc")
    return clauses


def sort_fields(index: type["Index"], spec: "SearchSpec") -> list[str]:
    return [
        solr_name(item.field)
        for item in spec.sort
        if item.field != SCORE and item.origin is None
    ]


def facet_request(index: type["Index"], facet: Any, spec: "SearchSpec") -> Json:
    field = solr_name(facet.field)
    excluded = [COLLAPSE_TAG]
    if isinstance(facet, TermsFacet) and facet.multi:
        excluded.append(SELECTION_TAG + facet.field)
    domain = {"excludeTags": ",".join(excluded)}
    if isinstance(facet, TermsFacet):
        requests: Json = {
            f"facet_{facet.field}": {
                "type": "terms",
                "field": field,
                "limit": facet.size,
                "sort": "count desc",
                "domain": domain,
            }
        }
        declared = index.get_field(facet.field)
        for n, value in enumerate(facet.selected):
            term = str(solr_value(declared, value))
            requests[f"sel_{n}_{facet.field}"] = {
                "type": "query",
                "q": f"{field}:{quoted(term)}",
                "domain": domain,
            }
        return requests
    if isinstance(facet, RangeFacet):
        declared = index.get_field(facet.field)
        requests = {}
        for n, (lower, upper) in enumerate(facet.ranges):
            low = "*" if lower is None else _range_bound(declared, lower)
            high = "*" if upper is None else _range_bound(declared, upper)
            requests[f"r{n}_{facet.field}"] = {
                "type": "query",
                "q": f"{field}:[{low} TO {high}}}",
                "domain": domain,
            }
        if facet.stats:
            requests[f"min_{facet.field}"] = f"min({field})"
            requests[f"max_{facet.field}"] = f"max({field})"
        return requests
    if isinstance(facet, StatsFacet):
        return {
            f"min_{facet.field}": f"min({field})",
            f"max_{facet.field}": f"max({field})",
        }
    if isinstance(facet, HistogramFacet):
        return {
            f"h_min_{facet.field}": f"min({field})",
            f"h_max_{facet.field}": f"max({field})",
        }
    raise UnsupportedFeature(type(facet).__qualname__, backend="solr")


def _range_bound(declared: Field[Any], value: Any) -> str:
    encoded = solr_value(declared, value)
    return quoted(encoded) if isinstance(encoded, str) else repr(encoded)


def histogram_request(
    index: type["Index"], facet: HistogramFacet, low: Any, high: Any, *, backend: str
) -> Json:
    field = solr_name(facet.field)
    domain = {"excludeTags": COLLAPSE_TAG}
    if isinstance(facet.interval, CalendarInterval):
        start = _calendar_start(str(low)[:10], facet.interval)
        return {
            "type": "range",
            "field": field,
            "start": f"{start}T00:00:00Z",
            "end": f"{str(high)[:10]}T00:00:00Z+1DAY",
            "gap": _CALENDAR_GAPS[facet.interval],
            "mincount": 1,
            "hardend": False,
            "domain": domain,
        }
    interval: float = float(facet.interval)
    buckets = numeric_buckets(
        float(low), float(high), interval, field=facet.field, backend=backend
    )
    start: float = edge(buckets.start, interval)
    end: float = edge(buckets.stop, interval)
    if (
        element(index.get_field(facet.field)).type_name == "integer"
        and interval.is_integer()
    ):
        # Integer fields take integer bounds.
        interval, start, end = int(interval), int(start), int(end)
    return {
        "type": "range",
        "field": field,
        "start": start,
        "end": end,
        "gap": interval,
        "mincount": 1,
        "domain": domain,
    }


def _calendar_start(day: str, interval: CalendarInterval) -> str:
    import datetime as dt

    date = dt.date.fromisoformat(day)
    if interval is CalendarInterval.WEEK:
        date -= dt.timedelta(days=date.weekday())
    elif interval is CalendarInterval.MONTH:
        date = date.replace(day=1)
    elif interval is CalendarInterval.YEAR:
        date = date.replace(month=1, day=1)
    return date.isoformat()


def histogram_result(
    index: type["Index"], facet: HistogramFacet, raw: Json | None
) -> FacetResult:
    declared = index.get_field(facet.field)
    buckets = []
    for bucket in (raw or {}).get("buckets", []):
        if not bucket["count"]:
            continue
        value = bucket["val"]
        if isinstance(facet.interval, CalendarInterval):
            key: Any = from_solr(declared, value)
            if element(declared).type_name == "datetime":
                key = key.date()
        elif (
            element(declared).type_name == "integer"
            and float(facet.interval).is_integer()
        ):
            key = int(value)
        elif element(declared).type_name == "decimal":
            key = element(declared).decode(str(value))
        else:
            key = float(value)
        buckets.append(Bucket(key, int(bucket["count"])))
    return FacetResult(facet.field, tuple(buckets))


def parse_response[I: "Index"](
    index: type[I], spec: "SearchSpec", body: Json
) -> "Results[I]":
    highlighting = body.get("highlighting", {})
    docs = body["response"]["docs"]
    natives = variants.native_variants(index)
    next_mark = body.get("nextCursorMark")
    hits = []
    for position, doc in enumerate(docs):
        doc_id = str(doc["id"])
        source = json.loads(doc[SOURCE_FIELD])
        values = []
        for name in sort_names(index, spec):
            item = next((s for s in spec.sort if s.field == name), None)
            if name == SCORE:
                values.append(doc.get("score"))
            elif item is not None and item.origin is not None:
                values.append(None)  # the distance; Solr's cursor holds it
            else:
                values.append(
                    _cursor_value(index.get_field(name), doc.get(solr_name(name)))
                )
        # The last hit's key ends in Solr's cursor mark, which continues
        # after it; the others end in their id.
        last = position == len(docs) - 1 and next_mark is not None
        sort_key = (*values, next_mark if last else doc_id)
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
                        for part in highlight.fragments(fragment, spec.snippets)
                    )
                    for name in spec.highlight
                    if fragments.get(solr_name(name))
                },
            )
        )
    raw_facets = body.get("facets", {})
    facets: dict[str, FacetResult] = {}
    for facet in spec.facets:
        facets[facet.field] = facet_result(index, facet, raw_facets)
    return Results(
        index=index,
        spec=spec,
        hits=tuple(hits),
        total=int(body["response"]["numFound"]),
        facets=FacetResults(facets),
        raw=body,
    )


def _cursor_value(declared: Field[Any], value: Any) -> Any:
    """A sort value as cursors carry it: what filters compare it with."""
    if value is None:
        return None
    sift_value = from_solr(declared, value)
    encoded = element(declared).to_json(sift_value)
    return encoded


def facet_result(index: type["Index"], facet: Any, raw: Json) -> FacetResult:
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
