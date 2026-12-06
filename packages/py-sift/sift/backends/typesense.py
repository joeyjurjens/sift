"""Typesense backend (``pip install django-sift[typesense]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.typesense.TypesenseBackend",
            "OPTIONS": {
                "nodes": ["http://localhost:8108"],
                "api_key": "...",
                "index_prefix": "myproject_",
                "collection_settings": {"token_separators": ["-"]},
                "client": {"connection_timeout_seconds": 5},
            },
        },
    }

How sift maps onto Typesense:

- Each sift index is an alias pointing at a collection named
  ``<alias>__<suffix>``; rebuilds fill a fresh collection and move the alias.
  ``setup()`` adds new fields in place.
- Only fields that are searched, filtered, faceted or sorted are in the
  schema; every value is stored. Dates, datetimes and decimals get numeric
  ``sift_n_<field>`` twins for ranges and sorting, geo fields a
  ``sift_geo_<field>`` geopoint, and ``sift_present`` lists the fields that
  have a value, which is how ``exists`` is filtered.
- Typesense has no NOT in filters, so negations are pushed down to the
  leaves (``!=``, ``:!=[...]``, opposite comparisons). Negated ``startswith``
  and geo filters raise ``UnsupportedFeature``.
- Field boosts become ``query_by_weights`` (integers, boost x 10).
- Typesense has one query string per search, so text queries must be a
  single ``Match``/``Phrase``/``Fuzzy``/``Autocomplete`` (optionally
  ``Pinned``, which uses native ``pinned_hits``).
- Multi-select facets are emulated with extra queries in one multi-search.
- Writes are synchronous, so they are visible as soon as they return.

``Search.native()`` hooks receive the main query's parameters (a dict) and
return a modified copy. ``backend.client`` is the native client.
"""

import math
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import typesense
from typesense.exceptions import ObjectNotFound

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
from sift.backends.base.features import Feature, Features, Limits
from sift.backends.base.loops import PerLoop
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
from sift.exceptions import (
    ConfigurationError,
    FieldError,
    SiftError,
    UnsupportedFeature,
)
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
    Within,
)
from sift.query.sorting import SCORE
from sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from sift.schema.fields import Field, GeoPointField, ListField, VectorField
from sift.schema.index import Document
from sift.schema.objects import NestedField

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Json = dict[str, Any]

GEO_PREFIX = "sift_geo_"
PRESENT_FIELD = "sift_present"
MAX_PAGE_SIZE = 250
NO_STOPWORDS = "siftnostopwordsplaceholder"
_INVALID_NAME = re.compile(r"[^A-Za-z0-9_.-]")
_SCHEMA_TYPES = {
    "text": "string",
    "keyword": "string",
    "integer": "int64",
    "float": "float",
    "boolean": "bool",
    # Kept as text, for facets; the numeric twin filters and sorts.
    "date": "string",
    "datetime": "string",
}
_VECTOR_DISTANCES = {Similarity.COSINE: "cosine", Similarity.DOT_PRODUCT: "ip"}
_OPPOSITE = {
    Comparison.EQ: Comparison.NE,
    Comparison.NE: Comparison.EQ,
    Comparison.GT: Comparison.LTE,
    Comparison.GTE: Comparison.LT,
    Comparison.LT: Comparison.GTE,
    Comparison.LTE: Comparison.GT,
}
_SYMBOLS = {
    Comparison.EQ: ":=",
    Comparison.NE: ":!=",
    Comparison.GT: ":>",
    Comparison.GTE: ":>=",
    Comparison.LT: ":<",
    Comparison.LTE: ":<=",
}

ELEMENTS_SUFFIX = "__elements"
FACET_QUERY_VALUES = 100
"""How many values a facet value search asks Typesense for."""


class ImportFailed(SiftError):
    pass


def attribute(index: type["Index"], name: str) -> str:
    """The schema field filters and sorting use for a sift field."""
    declared = index.get_field(name)
    if isinstance(declared, GeoPointField):
        return GEO_PREFIX + name
    if element(declared).type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def schema_fields(index: type["Index"]) -> list[Json]:
    searchable = {boost.field for boost in index.searchable_fields()}
    fields: list[Json] = []
    for name, declared in index.get_fields().items():
        inner = element(declared)
        many = isinstance(declared, ListField)
        indexed = name in searchable or declared.filterable or declared.facetable
        if isinstance(declared, VectorField):
            embed = engine_embed(declared)
            if embed is not None:
                # Typesense embeds the text field itself, with its model.
                fields.append(
                    {"name": text_attribute(name), "type": "string", "optional": True}
                )
                fields.append(
                    {"name": name, "type": "float[]", "embed": embed, "optional": True}
                )
                continue
            fields.append(
                {
                    "name": name,
                    "type": "float[]",
                    "num_dim": declared.dims,
                    "vec_dist": _VECTOR_DISTANCES.get(declared.similarity, "cosine"),
                    "optional": True,
                }
            )
            continue
        if isinstance(declared, GeoPointField):
            if declared.filterable:
                fields.append(
                    {"name": GEO_PREFIX + name, "type": "geopoint", "optional": True}
                )
            continue
        if inner.type_name in NUMERIC_SHADOW and (
            declared.filterable or declared.sortable or declared.facetable
        ):
            numeric = "float" if inner.type_name == "decimal" else "int64"
            fields.append(
                {
                    "name": NUMBER_PREFIX + name,
                    "type": numeric + ("[]" if many else ""),
                    "optional": True,
                    # Histograms count ranges of the numbers.
                    "facet": declared.facetable,
                }
            )
        if inner.type_name == "decimal":
            if declared.facetable:
                fields.append(
                    {
                        "name": name,
                        "type": "string[]" if many else "string",
                        "facet": True,
                        "optional": True,
                    }
                )
            continue
        if not (indexed or declared.sortable):
            continue
        spec: Json = {
            "name": name,
            "type": _SCHEMA_TYPES[inner.type_name] + ("[]" if many else ""),
            "optional": True,
            "facet": declared.facetable,
        }
        if declared.sortable and inner.type_name in ("text", "keyword") and not many:
            spec["sort"] = True
        if inner.type_name == "text" and inner.language:
            # Tokenized and stemmed (Snowball) in the field's language.
            spec.update(locale=inner.language, stem=True)
        # Per-field Typesense settings, e.g. {"locale": "nl", "stem": True}.
        spec.update(declared.options.get("typesense", {}))
        fields.append(spec)
    fields.append({"name": PRESENT_FIELD, "type": "string[]", "optional": True})
    for name, nested in nested_fields(index).items():
        fields.append(
            {"name": elements_name(name), "type": "object[]", "optional": True}
        )
        for attr, leaf in nested.leaves.items():
            if not leaf.filterable:
                continue
            inner = element(leaf)
            kind = (
                ("float" if inner.type_name == "decimal" else "int64")
                if inner.type_name in NUMERIC_SHADOW
                else _SCHEMA_TYPES[inner.type_name]
            )
            fields.append(
                {
                    "name": f"{elements_name(name)}.{attr}",
                    "type": kind + "[]",
                    "optional": True,
                }
            )
    return fields


def nested_fields(index: type["Index"]) -> dict[str, NestedField[Any]]:
    return {
        name: composite
        for name, composite in index._objects.items()
        if isinstance(composite, NestedField)
    }


def elements_name(name: str) -> str:
    """Where a nested field's elements are indexed whole, for ``match()``.

    Next to the stored elements and their flat sub-fields, so those keep
    their usual types and shadow fields.
    """
    return f"{name}{ELEMENTS_SUFFIX}"


def _element_value(declared: Field[Any], value: Any) -> Any:
    inner = element(declared)
    if value is None:
        return None
    if inner.type_name in NUMERIC_SHADOW:
        return number(inner, value)
    return inner.to_json(value)


DEFAULT_EMBED_MODEL: Json = {"model_name": "ts/all-MiniLM-L12-v2"}
"""What ``options={"typesense": {"embed": True}}`` uses: a built-in model
Typesense downloads and runs itself, with no API key."""


def text_attribute(name: str) -> str:
    """The field holding the text Typesense embeds for vector field ``name``."""
    return f"sift_text_{name}"


def engine_embed(declared: VectorField) -> Json | None:
    """The field's ``embed`` schema settings, if Typesense embeds it.

    ``True`` uses the built-in default model; a mapping is Typesense's own
    ``model_config`` (e.g. an OpenAI model and key), or a whole ``embed``.
    """
    configured = declared.options.get("typesense", {}).get("embed")
    if not configured:
        return None
    if configured is True:
        configured = {"model_config": DEFAULT_EMBED_MODEL}
    elif "model_config" not in configured:
        configured = {"model_config": dict(configured)}
    return {"from": [text_attribute(declared.name)], **configured}


def engine_embedded(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, declared in index.get_fields().items()
        if isinstance(declared, VectorField) and engine_embed(declared) is not None
    )


def to_typesense(index: type["Index"], doc: Document) -> Json:
    body = {**index.to_json(doc.data), "id": doc.id}
    for name in engine_embedded(index):
        value = body.get(name)
        if isinstance(value, str):
            # Typesense embeds this text into the vector field.
            body[text_attribute(name)] = body.pop(name)
    present = []
    for name, declared in index.get_fields().items():
        value = doc.data.get(name)
        if value is not None and value != [] and value != "":
            present.append(name)
        if isinstance(declared, GeoPointField):
            if value is not None:
                body[GEO_PREFIX + name] = [value.lat, value.lon]
        elif element(declared).type_name in NUMERIC_SHADOW:
            body[NUMBER_PREFIX + name] = numbers(declared, value)
    body[PRESENT_FIELD] = present
    for name, nested in nested_fields(index).items():
        body[elements_name(name)] = [
            {
                attr: _element_value(leaf, item.get(attr))
                for attr, leaf in nested.leaves.items()
                if leaf.filterable and item.get(attr) is not None
            }
            for item in doc.data.get(name) or ()
        ]
    # Typesense rejects explicit nulls for optional fields; leave them out.
    return {key: value for key, value in body.items() if value is not None}


def literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    text = str(value)
    if "`" in text:
        raise UnsupportedFeature(
            f"filter values containing backticks ({text!r})", backend="typesense"
        )
    return f"`{text}`"


def negate(node: Node, alias: str) -> Node:
    """``Not(node)`` without the ``Not``: Typesense filters have no NOT operator."""
    if isinstance(node, Not):
        return node.child
    if isinstance(node, And):
        return Or(tuple(negate(child, alias) for child in node.children))
    if isinstance(node, Or):
        return And(tuple(negate(child, alias) for child in node.children))
    if isinstance(node, Compare):
        flipped = Compare(node.field, _OPPOSITE[node.op], node.value)
        if node.op in (Comparison.EQ, Comparison.NE):
            return flipped  # != already keeps documents without the field
        return Or((flipped, Not(Exists(node.field))))
    if isinstance(node, AnyOf):
        return And(
            tuple(Compare(node.field, Comparison.NE, value) for value in node.values)
        )
    if isinstance(node, Range):
        parts: list[Node] = [Not(Exists(node.field))]
        if node.gte is not None:
            parts.append(Compare(node.field, Comparison.LT, node.gte))
        if node.lte is not None:
            parts.append(Compare(node.field, Comparison.GT, node.lte))
        return Or(tuple(parts))
    if isinstance(node, Exists | DocumentIds):
        return Not(node)  # compiled directly
    if isinstance(node, Within):
        raise UnsupportedFeature(
            "excluding by match()",
            backend=alias,
            hint="Typesense can't negate a filter on nested elements.",
        )
    raise UnsupportedFeature(
        f"excluding by {type(node).__qualname__}",
        backend=alias,
        hint="Typesense filters have no NOT; only comparisons can be negated.",
    )


def _longitude(degrees: float) -> float:
    """Back into -180 to 180, keeping 180 itself (an east edge)."""
    return degrees if -180 <= degrees <= 180 else (degrees + 180) % 360 - 180


class FilterCompiler(Compiler[str]):
    """Sift filter nodes as a Typesense ``filter_by`` expression."""

    def __init__(self, index: type["Index"], alias: str) -> None:
        self.index = index
        self.alias = alias

    def _value(self, name: str, value: Any) -> str:
        inner = element(self.index.get_field(name))
        if inner.type_name in NUMERIC_SHADOW:
            return literal(number(inner, value))
        return literal(inner.to_json(value))

    @handles(And)
    def and_(self, node: And) -> str:
        return " && ".join(f"({self.compile(child)})" for child in node.children)

    @handles(Or)
    def or_(self, node: Or) -> str:
        return " || ".join(f"({self.compile(child)})" for child in node.children)

    @handles(Not)
    def not_(self, node: Not) -> str:
        child = node.child
        if isinstance(child, Exists):
            return f"{PRESENT_FIELD}:!={literal(child.field)}"
        if isinstance(child, DocumentIds):
            if not child.ids:
                return f"{PRESENT_FIELD}:!=`\x00`"
            return f"id:!=[{', '.join(literal(i) for i in child.ids)}]"
        return self.compile(negate(child, self.alias))

    @handles(Within)
    def within(self, node: Within) -> str:
        scoped = ElementFilterCompiler(self.index, self.alias, node.path)
        return f"{elements_name(node.path)}.{{{scoped.compile(node.child)}}}"

    def name_of(self, field: str) -> str:
        return attribute(self.index, field)

    @handles(Compare)
    def compare(self, node: Compare) -> str:
        name = self.name_of(node.field)
        return f"{name}{_SYMBOLS[node.op]}{self._value(node.field, node.value)}"

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> str:
        values = ", ".join(self._value(node.field, value) for value in node.values)
        return f"{self.name_of(node.field)}:=[{values}]"

    @handles(Range)
    def range(self, node: Range) -> str:
        name = self.name_of(node.field)
        bounds = [
            f"{name}{symbol}{self._value(node.field, value)}"
            for symbol, value in ((":>=", node.gte), (":<=", node.lte))
            if value is not None
        ]
        return " && ".join(bounds) or f"{PRESENT_FIELD}:!=`\x00`"

    @handles(Exists)
    def exists(self, node: Exists) -> str:
        return f"{PRESENT_FIELD}:={literal(node.field)}"

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> str:
        # Quoted, so the prefix can't end the clause and start another.
        return f"{node.field}:{literal(node.value)}*"

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> str:
        return f"{GEO_PREFIX}{node.field}:({node.lat!r}, {node.lon!r}, {node.km!r} km)"

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> str:
        # Polygon edges are great circles, which bow away from the box's
        # parallels and take the short way round the world; points every
        # degree or two keep the edges on the parallels, also across the
        # antimeridian (left > right).
        width = (node.right - node.left) % 360 or (
            360 if node.left != node.right else 0
        )
        steps = max(1, math.ceil(width / 2))
        longitudes = [
            _longitude(node.left + width * n / steps) for n in range(steps + 1)
        ]
        corners = [
            *((node.top, lon) for lon in longitudes),
            *((node.bottom, lon) for lon in reversed(longitudes)),
        ]
        points = ", ".join(f"{lat!r}, {lon!r}" for lat, lon in corners)
        return f"{GEO_PREFIX}{node.field}:({points})"

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> str:
        points = ", ".join(f"{lat!r}, {lon!r}" for lat, lon in node.points)
        return f"{GEO_PREFIX}{node.field}:({points})"

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> str:
        if not node.ids:
            return f"{PRESENT_FIELD}:=`\x00`"
        return f"id:=[{', '.join(literal(i) for i in node.ids)}]"

    @handles(TextNode)
    def text(self, node: TextNode) -> str:
        raise TypeError("Text queries belong in search(), not filter().")


class ElementFilterCompiler(FilterCompiler):
    """Filters inside ``match()``: on one element, by the element's own names.

    Typesense evaluates ``!=`` inside an element filter over the whole
    document, so negations are refused rather than answered wrongly.
    """

    def __init__(self, index: type["Index"], alias: str, path: str) -> None:
        super().__init__(index, alias)
        self.prefix = f"{path}."

    def name_of(self, field: str) -> str:
        if not self.index.get_field(field).filterable:
            raise FieldError(f"{field!r} isn't filterable.")
        return field.removeprefix(self.prefix)

    def refuse(self, what: str) -> UnsupportedFeature:
        return UnsupportedFeature(
            f"{what} inside match()",
            backend=self.alias,
            hint="Typesense filters on nested elements take positive comparisons.",
        )

    @handles(Not)
    def not_(self, node: Not) -> str:
        raise self.refuse("negation")

    @handles(Compare)
    def compare(self, node: Compare) -> str:
        if node.op is Comparison.NE:
            raise self.refuse("!=")
        return super().compare(node)

    @handles(Exists)
    def exists(self, node: Exists) -> str:
        raise self.refuse("exists()")

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> str:
        raise self.refuse("startswith()")


def text_params(index: type["Index"], node: Node | None, alias: str) -> Json:
    """Search parameters for a spec's text query."""
    if node is None or isinstance(node, Everything):
        return {"q": "*", "query_by": _query_by(index.searchable_fields())}
    if isinstance(node, Pinned):
        if any("," in doc_id or ":" in doc_id for doc_id in node.ids):
            raise UnsupportedFeature(
                "pinning ids containing ',' or ':'",
                backend=alias,
                hint="Typesense's pinned_hits can't express them.",
            )
        pins = ",".join(f"{doc_id}:{n}" for n, doc_id in enumerate(node.ids, 1))
        return {
            **text_params(index, node.query, alias),
            "pinned_hits": pins,
            "filter_curated_hits": True,
        }
    if isinstance(node, NearestText):
        # Typesense embeds the query with the field's model: a semantic search.
        return {
            "q": node.text,
            "query_by": node.field,
            "vector_query": f"{node.field}:([], k:{node.k})",
            "exclude_fields": node.field,
            "prefix": "false",
        }
    if isinstance(node, Hybrid):
        # Typesense's hybrid search: keywords and the embedded query, fused
        # with alpha as the vector side's weight.
        text = text_params(index, node.text, alias)
        field = node.vector.field
        text["query_by"] = f"{text['query_by']},{field}"
        if "query_by_weights" in text:
            text["query_by_weights"] = f"{text['query_by_weights']},10"
        text["vector_query"] = f"{field}:([], alpha:{node.semantic_ratio!r})"
        text["exclude_fields"] = field
        return text
    if isinstance(node, Nearest):
        declared = index.get_field(node.field)
        assert isinstance(declared, VectorField)
        if declared.similarity not in _VECTOR_DISTANCES:
            raise UnsupportedFeature(
                f"{declared.similarity} vectors",
                backend=alias,
                hint="Typesense compares vectors by cosine or inner product.",
            )
        values = ",".join(repr(x) for x in node.vector)
        return {
            "q": "*",
            "vector_query": f"{node.field}:([{values}], k:{node.k})",
            "exclude_fields": node.field,
        }
    mixed = _profile_params(node)
    if mixed is not None:
        return mixed
    if not isinstance(node, TextNode):
        raise UnsupportedFeature(
            f"{type(node).__qualname__} text queries",
            backend=alias,
            hint="Typesense takes one query string; combine words in one Match.",
        )
    fields = node.fields or (
        index.autocomplete_fields()
        if isinstance(node, Autocomplete)
        else index.searchable_fields()
    )
    params: Json = {"q": node.text, **_weighted(fields)}
    if isinstance(node, UserQuery):
        parsed = syntax.parse(node.text)
        # Typesense reads quotes and -exclusions itself; "or" it can't, so
        # such queries let words drop instead of requiring all of them.
        params.update(q=syntax.to_string(parsed) or "*", prefix="false")
        if not parsed.has_or:
            params["drop_tokens_threshold"] = 0
        return params
    if isinstance(node, Phrase):
        params["q"] = f'"{node.text.replace(chr(34), " ")}"'
    elif isinstance(node, Autocomplete):
        params.update(prefix=",".join(["true"] * len(fields)), drop_tokens_threshold=0)
    else:
        params["prefix"] = "false"
        if isinstance(node, Fuzzy):
            params["num_typos"] = 2 if node.distance is None else node.distance
            params["typo_tokens_threshold"] = 100
        elif isinstance(node, Match) and node.operator is Operator.AND:
            params["drop_tokens_threshold"] = 0
    return params


def _profile_params(node: Node) -> Json | None:
    """A profile mixing ways of matching (``Or`` of the same text over
    different fields) as one Typesense query: each field matched as a
    prefix or not (``prefix`` per field) and with its weight; fuzzy fields
    keep Typesense's typo tolerance. Phrases are read as words here."""
    if not isinstance(node, Or) or not node.children:
        return None
    children = [child for child in node.children if isinstance(child, TextNode)]
    if len(children) != len(node.children) or len({c.text for c in children}) != 1:
        return None
    fields: list[FieldBoost] = []
    prefix: list[str] = []
    for child in children:
        for boost in child.fields:
            if boost.field in (f.field for f in fields):
                continue
            fields.append(boost)
            prefix.append("true" if isinstance(child, Autocomplete) else "false")
    if not fields:
        return None
    return {
        "q": children[0].text,
        **_weighted(tuple(fields)),
        "prefix": ",".join(prefix),
    }


def _query_by(fields: Iterable[FieldBoost]) -> str:
    return ",".join(boost.field for boost in fields)


def _weighted(fields: tuple[FieldBoost, ...]) -> Json:
    return {
        "query_by": _query_by(fields),
        "query_by_weights": ",".join(
            str(max(0, min(127, round(boost.boost * 10)))) for boost in fields
        ),
    }


def sort_by(index: type["Index"], spec: "SearchSpec") -> str | None:
    parts = []
    for item in spec.sort:
        direction = "desc" if item.descending else "asc"
        if item.field == SCORE:
            parts.append(f"_text_match:{direction}")
        elif item.origin is not None:
            lat, lon = item.origin
            parts.append(f"{GEO_PREFIX}{item.field}({lat!r}, {lon!r}):{direction}")
        else:
            name = attribute(index, item.field)
            parts.append(f"{name}(missing_values: last):{direction}")
    return ",".join(parts) or None


@dataclass
class Plan:
    """The main query plus one per multi-select facet, without its own selection."""

    main: Json
    facets: dict[str, Json] = field(default_factory=dict)
    common: Json = field(default_factory=dict)
    narrowed: str | None = None

    def queries(self) -> list[Json]:
        return [self.main, *self.facets.values()]


def plan(index: type["Index"], spec: "SearchSpec", collection: str, alias: str) -> Plan:
    filters = FilterCompiler(index, alias)
    text = text_params(index, spec.query, alias)
    base = [filters.compile(node) for node in spec.filters]
    selections = {
        facet.field: filters.compile(AnyOf(facet.field, facet.selected))
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.selected
    }

    def joined(clauses: Iterable[str]) -> str | None:
        clauses = [clause for clause in clauses if clause]
        return " && ".join(f"({clause})" for clause in clauses) or None

    common: Json = {"collection": collection, **text}
    if text.get("q", "*") != "*":
        common["stopwords"] = f"{collection}-stopwords"
    main: Json = {
        **common,
        "page": spec.page,
        "per_page": spec.page_size,
    }
    if (narrowed := joined([*base, *selections.values()])) is not None:
        main["filter_by"] = narrowed
    if (sort := sort_by(index, spec)) is not None:
        main["sort_by"] = sort
    if spec.fields is not None:
        main["include_fields"] = ",".join(["id", *spec.fields])
    if spec.highlight:
        names = ",".join(spec.highlight)
        main.update(
            highlight_fields=names,
            highlight_full_fields=names,
            highlight_start_tag=highlight.START,
            highlight_end_tag=highlight.END,
        )
    else:
        main["highlight_fields"] = "none"
    disjunctive = {
        facet.field
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.multi and facet.selected
    }
    terms = [facet for facet in spec.facets if isinstance(facet, TermsFacet)]
    plain = [facet for facet in terms if facet.field not in disjunctive]
    if spec.collapse is not None:
        # group_by would count groups; facets count documents everywhere.
        disjunctive |= {facet.field for facet in plain}
        plain = []
    if plain:
        main["facet_by"] = ",".join(facet.field for facet in plain)
        main["max_facet_values"] = max(facet.size for facet in plain)
    if spec.collapse is not None:
        main.update(group_by=spec.collapse, group_limit=1)
    result = Plan(main, common=common, narrowed=joined([*base, *selections.values()]))
    for facet in terms:
        if facet.field not in disjunctive:
            continue
        own_excluded = facet.multi and bool(facet.selected)
        others = [
            s
            for name, s in selections.items()
            if not (own_excluded and name == facet.field)
        ]
        query = {
            **common,
            "facet_by": facet.field,
            "max_facet_values": facet.size,
            "per_page": 0,
            "highlight_fields": "none",
        }
        query.pop("pinned_hits", None)
        if (narrowed_others := joined([*base, *others])) is not None:
            query["filter_by"] = narrowed_others
        result.facets[facet.field] = query
    return result


class TypesenseRebuild(Rebuild):
    """Fill a fresh collection, then point the alias at it.

    A second alias, ``<alias>__rebuilding``, marks the new collection while
    the rebuild runs, so every process's writes reach it too.
    """

    def __init__(self, backend: "TypesenseBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.marker = rebuild_marker(self.alias)
        stale = backend.alias_target(self.marker)
        if stale is not None:  # left by an interrupted rebuild
            backend.drop_collection(stale)
        self.collection = backend.create_collection(index)
        backend.client.aliases.upsert(self.marker, {"collection_name": self.collection})
        backend.note_rebuild(index, self.collection)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.import_documents(self.collection, self.index, list(docs))

    def promote(self) -> None:
        backend = self.backend
        previous = backend.alias_target(self.alias)
        backend.client.aliases.upsert(self.alias, {"collection_name": self.collection})
        backend.client.aliases[self.marker].delete()
        if previous is not None and previous != self.collection:
            backend.drop_collection(previous)
        backend.note_rebuild(self.index, None)

    def abort(self) -> None:
        self.backend.client.aliases[self.marker].delete()
        self.backend.drop_collection(self.collection)
        self.backend.note_rebuild(self.index, None)


def rebuild_marker(alias: str) -> str:
    return f"{alias}__rebuilding"


class TypesenseBackend(BaseBackend):
    family = "typesense"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_LANGUAGE,
                Feature.PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO,
                Feature.FACET_TERMS,
                Feature.FACET_SEARCH,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.VECTOR_SEARCH,
                Feature.SYNONYMS,
                Feature.STOPWORDS,
                Feature.COLLAPSE,
                Feature.USER_SYNTAX,
            }
        ),
        emulated=frozenset(
            {
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.SUGGEST,
            }
        ),
        limits=Limits(max_page_size=MAX_PAGE_SIZE),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        nodes = self.options.get("nodes", ["http://localhost:8108"])
        self.nodes: list[str] = [nodes] if isinstance(nodes, str) else list(nodes)
        self.api_key: str = self.options.get("api_key", "")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.collection_settings: Json = dict(
            self.options.get("collection_settings", {})
        )
        self.client_options: Json = dict(self.options.get("client", {}))
        self.model_timeout: float = float(self.options.get("model_timeout", 600))
        self._client: typesense.Client | None = None
        self._model_client: typesense.Client | None = None
        self._async_clients: PerLoop[typesense.AsyncClient] = PerLoop(
            lambda: typesense.AsyncClient(
                cast(Any, {**self._client_config(), **self.client_options})
            )
        )

    @property
    def client(self) -> typesense.Client:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = self._new_client()
        return self._client

    def client_for(self, index: type["Index"]) -> typesense.Client:
        """The client for writes: a patient one where Typesense embeds, as
        creating the collection downloads the model and imports run it."""
        if not engine_embedded(index):
            return self.client
        if self._model_client is None:
            self._model_client = self._new_client(
                connection_timeout_seconds=self.model_timeout, num_retries=0
            )
        return self._model_client

    def _new_client(self, **overrides: Any) -> typesense.Client:
        config = {**self._client_config(), **self.client_options, **overrides}
        return typesense.Client(cast(Any, config))

    def _client_config(self) -> Json:
        nodes = []
        for url in self.nodes:
            parts = urlsplit(url)
            nodes.append(
                {
                    "host": parts.hostname or "localhost",
                    "port": str(
                        parts.port or (443 if parts.scheme == "https" else 8108)
                    ),
                    "protocol": parts.scheme or "http",
                }
            )
        return {"api_key": self.api_key, "nodes": nodes}

    def alias_name(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def alias_target(self, alias: str) -> str | None:
        try:
            return self.client.aliases[alias].retrieve()["collection_name"]
        except ObjectNotFound:
            return None

    def synonym_set(self, index: type["Index"]) -> str:
        return f"{self.alias_name(index)}-synonyms"

    def stopword_set(self, index: type["Index"]) -> str:
        return f"{self.alias_name(index)}-stopwords"

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        # Typesense refuses empty sets, and every search names this one, so
        # "no stopwords" is a placeholder no text contains.
        listed = sorted(words) or [NO_STOPWORDS]
        self.client.stopwords.upsert(
            self.stopword_set(index), cast(Any, {"stopwords": listed})
        )

    def set_synonyms(self, index: type["Index"], rules: Any) -> None:
        items = [
            {"id": str(n), "root": term, "synonyms": alternatives}
            for n, (term, alternatives) in enumerate(synonyms.pairs(rules).items())
        ]
        self.client.synonym_sets[self.synonym_set(index)].upsert(
            cast(Any, {"items": items})
        )

    def create_collection(self, index: type["Index"]) -> str:
        name = f"{self.alias_name(index)}__{uuid.uuid4().hex[:8]}"
        self.set_synonyms(index, synonyms.rules.for_index(index))
        self.set_stopwords(index, stopwords.rules.for_index(index))
        schema = {
            "name": name,
            "fields": schema_fields(index),
            "enable_nested_fields": bool(nested_fields(index)),
            "synonym_sets": [self.synonym_set(index)],
            **self.collection_settings,
        }
        self.client_for(index).collections.create(cast(Any, schema))
        return name

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        target = self.alias_target(alias)
        if target is None:
            self.client.aliases.upsert(
                alias, {"collection_name": self.create_collection(index)}
            )
            return
        current = self.client.collections[target].retrieve()
        if nested_fields(index) and not current.get("enable_nested_fields"):
            raise ConfigurationError(
                f"{alias} was created without nested fields; rebuild it "
                "(sift rebuild) to add a NestedField."
            )
        existing = {spec["name"]: spec for spec in current["fields"]}
        updates: list[Json] = []
        for spec in schema_fields(index):
            have = existing.get(spec["name"])
            if have is None:
                updates.append(spec)
            elif any(have.get(key, False) != value for key, value in spec.items()):
                # Typesense redefines a field in place: drop it, add it anew.
                updates += [{"name": spec["name"], "drop": True}, spec]
        changes: dict[str, Any] = {}
        if updates:
            changes["fields"] = updates
        self.set_synonyms(index, synonyms.rules.for_index(index))
        self.set_stopwords(index, stopwords.rules.for_index(index))
        if self.synonym_set(index) not in (current.get("synonym_sets") or []):
            changes["synonym_sets"] = [self.synonym_set(index)]
        if changes:
            self.client.collections[target].update(cast(Any, changes))

    def import_documents(
        self, collection: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if not docs:
            return WriteResult(self.alias, 0)
        results = (
            self.client_for(index)
            .collections[collection]
            .documents.import_(
                [to_typesense(index, doc) for doc in docs], {"action": "upsert"}
            )
        )
        failures = [result for result in results if not result.get("success")]
        if failures:
            raise ImportFailed(
                f"Typesense rejected {len(failures)} of {len(docs)} documents; "
                f"first error: {failures[0].get('error')}"
            )
        return WriteResult(self.alias, len(docs))

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return self.import_documents(self.alias_name(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return self._delete_in(self.alias_name(index), index, ids)

    def _delete_in(
        self, collection: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        if not ids:
            return WriteResult(self.alias, 0)
        compiled = FilterCompiler(index, self.alias).compile(DocumentIds(tuple(ids)))
        response = self.client.collections[collection].documents.delete(
            {"filter_by": compiled}
        )
        return WriteResult(self.alias, response.get("num_deleted", 0))

    def drop_collection(self, name: str) -> None:
        try:
            self.client.collections[name].delete()
        except ObjectNotFound:
            pass

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return self.alias_target(rebuild_marker(self.alias_name(index)))

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.import_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self._delete_in(target, index, ids)

    def _clear(self, index: type["Index"]) -> WriteResult:
        alias = self.alias_name(index)
        if self.alias_target(alias) is None:
            return WriteResult(self.alias, 0)
        response = self.client.collections[alias].documents.delete({"truncate": True})
        return WriteResult(self.alias, response.get("num_deleted", 0))

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return TypesenseRebuild(self, index)

    def plan(self, index: type["Index"], spec: "SearchSpec") -> Plan:
        result = plan(index, spec, self.alias_name(index), self.alias)
        for hook in spec.native:
            result.main = hook(dict(result.main)) or result.main
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for the admin sandbox."""
        return {"searches": self.plan(index, spec).queries()}

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        results = self._search(index, spec)
        histograms = self._histograms(index, spec)
        if not histograms:
            return results
        return replace(results, facets=FacetResults({**results.facets, **histograms}))

    def _multi(self, searches: list[Json]) -> list[Json]:
        if not searches:
            return []
        response = self.client.multi_search.perform(cast(Any, {"searches": searches}))
        results: list[Json] = list(cast(Any, response)["results"])
        for result in results:
            if "error" in result:
                raise SiftError(f"Typesense: {result['error']}")
        return results

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Typesense's ``facet_query``, within the search's query and filters."""
        inner = element(index.get_field(field))
        if inner.type_name not in TEXT_TYPES:
            return super()._facet_values(index, spec, field, prefix, size)
        search_plan = self.plan(index, spec)
        query: Json = {
            **search_plan.common,
            "facet_by": field,
            # Typesense reads the query up to a comma as the next facet's.
            "facet_query": f"{field}:{prefix.replace(',', ' ')}",
            "max_facet_values": FACET_QUERY_VALUES,
            "per_page": 0,
            "highlight_fields": "none",
        }
        query.pop("pinned_hits", None)
        if search_plan.narrowed is not None:
            query["filter_by"] = search_plan.narrowed
        (result,) = self._multi([query])
        counts = next(
            (
                c["counts"]
                for c in result.get("facet_counts", [])
                if c["field_name"] == field
            ),
            [],
        )
        ranked = sorted(counts, key=lambda c: (-c["count"], str(c["value"])))
        return [
            Bucket(facet_value(inner, str(c["value"])), c["count"])
            for c in ranked
            if value_matches(c["value"], prefix)
        ][:size]

    def _histograms(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> dict[str, FacetResult]:
        """Histogram, range and stats facets: min and max where needed, then
        range facets counting each bucket or range."""
        facets = [
            facet
            for facet in spec.facets
            if isinstance(facet, HistogramFacet | RangeFacet | StatsFacet)
        ]
        if not facets:
            return {}
        search_plan = plan(index, spec, self.alias_name(index), self.alias)
        base = {**search_plan.common, "per_page": 0, "highlight_fields": "none"}
        base.pop("pinned_hits", None)
        if search_plan.narrowed:
            base["filter_by"] = search_plan.narrowed
        needs_stats = [
            facet
            for facet in facets
            if not isinstance(facet, RangeFacet) or facet.stats
        ]
        responses = self._multi(
            [{**base, "facet_by": attribute(index, f.field)} for f in needs_stats]
        )
        bounds: dict[str, dict[str, Any]] = {}
        for facet, response in zip(needs_stats, responses, strict=True):
            entry = next(iter(response.get("facet_counts") or []), {})
            bounds[facet.field] = entry.get("stats") or {}
        searches, planned = [], []
        for facet in facets:
            declared = element(index.get_field(facet.field))
            whole = declared.type_name not in ("decimal", "float")

            def bound(value: Any, whole: bool = whole) -> str:
                # Lower bounds are inclusive and upper ones exclusive, so on
                # whole numbers both round up: [89.5, 120.5) holds 90 to 120.
                if value is None:
                    return ""
                return str(math.ceil(value)) if whole else repr(float(value))

            if isinstance(facet, HistogramFacet):
                found = bounds.get(facet.field) or {}
                if "min" not in found:
                    continue
                histogram = histogram_buckets(
                    declared, facet, found["min"], found["max"], backend=self.alias
                )
                keyed = [(b.key, b.lower, b.upper) for b in histogram]
            elif isinstance(facet, RangeFacet):
                keyed = [
                    (
                        (lower, upper),
                        None if lower is None else stored_number(declared, lower),
                        None if upper is None else stored_number(declared, upper),
                    )
                    for lower, upper in facet.ranges
                ]
            else:
                continue
            ranges = ", ".join(
                f"b{n}:[{bound(lower)}, {bound(upper)}]"
                for n, (_, lower, upper) in enumerate(keyed)
            )
            searches.append(
                {
                    **base,
                    "facet_by": f"{attribute(index, facet.field)}({ranges})",
                    # Also caps the distinct values a range facet counts.
                    "max_facet_values": 1_000_000,
                }
            )
            planned.append((facet, keyed))
        results: dict[str, FacetResult] = {}
        for facet, response in zip(
            [facet for facet, _ in planned], self._multi(searches), strict=True
        ):
            keyed = dict(planned)[facet]
            entry = next(iter(response.get("facet_counts") or []), {})
            counts = {item["value"]: item["count"] for item in entry.get("counts", [])}
            buckets = [
                Bucket(key, counts.get(f"b{n}", 0))
                for n, (key, _, _) in enumerate(keyed)
            ]
            if isinstance(facet, HistogramFacet):
                buckets = [bucket for bucket in buckets if bucket.count]
            results[facet.field] = FacetResult(facet.field, tuple(buckets))
        for facet in facets:
            declared = element(index.get_field(facet.field))
            stats = None
            if facet.field in bounds:
                found = bounds[facet.field]
                stats = Stats(
                    from_number(declared, found.get("min")),
                    from_number(declared, found.get("max")),
                )
            if isinstance(facet, StatsFacet):
                results[facet.field] = FacetResult(facet.field, (), stats)
            elif isinstance(facet, RangeFacet):
                results[facet.field] = replace(
                    results.get(facet.field, FacetResult(facet.field, ())), stats=stats
                )
            else:
                results.setdefault(facet.field, FacetResult(facet.field, ()))
        return results

    @property
    def async_client(self) -> typesense.AsyncClient:
        """The native async client for the running event loop."""
        return self._async_clients.get()

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        if any(
            isinstance(facet, HistogramFacet | RangeFacet | StatsFacet)
            for facet in spec.facets
        ):
            # Follow-up queries: run the sync path off the event loop.
            return await super()._aexecute(index, spec)
        search_plan = self.plan(index, spec)
        response = await self.async_client.multi_search.perform(
            cast(Any, {"searches": search_plan.queries()})
        )
        responses: list[Json] = list(cast(Any, response)["results"])
        for result in responses:
            if "error" in result:
                raise SiftError(f"Typesense: {result['error']}")
        return self._results(index, spec, search_plan, responses)

    def _search[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        search_plan = self.plan(index, spec)
        response = self.client.multi_search.perform(
            cast(Any, {"searches": search_plan.queries()})
        )
        responses: list[Json] = list(cast(Any, response)["results"])
        for result in responses:
            if "error" in result:
                raise SiftError(f"Typesense: {result['error']}")
        return self._results(index, spec, search_plan, responses)

    def _results[I: "Index"](
        self,
        index: type[I],
        spec: "SearchSpec",
        search_plan: Plan,
        responses: list[Json],
    ) -> "Results[I]":
        main, *facet_responses = responses
        counts: dict[str, list[Json]] = {
            entry["field_name"]: entry["counts"]
            for entry in main.get("facet_counts", [])
        }
        for name, response in zip(search_plan.facets, facet_responses, strict=True):
            for entry in response.get("facet_counts", []):
                counts[entry["field_name"]] = entry["counts"]
        facets = {
            facet.field: self._facet(index, facet, counts.get(facet.field, []))
            for facet in spec.facets
            if isinstance(facet, TermsFacet)
        }
        return Results(
            index=index,
            spec=spec,
            hits=tuple(
                self._hit(index, spec, raw)
                for raw in (
                    [group["hits"][0] for group in main.get("grouped_hits", [])]
                    if spec.collapse is not None
                    else main.get("hits", [])
                )
            ),
            total=main.get("found", 0),
            facets=FacetResults(facets),
            raw=responses if len(responses) > 1 else main,
        )

    def _hit[I: "Index"](self, index: type[I], spec: "SearchSpec", raw: Json) -> Hit[I]:
        document = raw["document"]
        data = {name: document.get(name) for name in index.get_fields()}
        highlights = {}
        for name in spec.highlight:
            entry = (raw.get("highlight") or {}).get(name)
            entries = entry if isinstance(entry, list) else [entry]
            marked = tuple(
                part
                for item in entries
                if isinstance(item, dict) and highlight.has_match(item.get("value"))
                for part in highlight.fragments(item["value"], spec.snippets)
            )
            if marked:
                highlights[name] = marked
        score = raw.get("text_match") if spec.query is not None else None
        if "vector_distance" in raw:
            # Cosine/inner-product distance (lower is closer) as a similarity.
            score = 1 - raw["vector_distance"] / 2
        return Hit(
            id=str(document["id"]),
            doc=index.from_document(
                Document(str(document["id"]), index.from_json(data))
            ),
            score=None if score is None else float(score),
            highlights=highlights,
        )

    def _facet(
        self, index: type["Index"], facet: TermsFacet, entries: list[Json]
    ) -> FacetResult:
        inner = element(index.get_field(facet.field))
        raw = {str(entry["value"]): entry["count"] for entry in entries}
        ranked = sorted(raw.items(), key=lambda item: (-item[1], item[0]))
        values = {facet_value(inner, key): count for key, count in ranked[: facet.size]}
        for value in facet.selected:
            values.setdefault(value, raw.get(str(inner.to_json(value)), 0))
        selected = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(value, count, value in selected)
                for value, count in values.items()
            ),
        )

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Words that typo-tolerant searches for each typed word actually matched
        (Typesense reports them as ``matched_tokens``), counted over the top hits."""
        searchable = {boost.field for boost in index.searchable_fields()}
        query_by = ",".join(name for name in fields if name in searchable)
        searches = [
            {
                "collection": self.alias_name(index),
                "q": word,
                "query_by": query_by,
                "num_typos": 2,
                "typo_tokens_threshold": 100,
                "prefix": "false",
                "highlight_fields": query_by,
                "per_page": 25,
            }
            for word in words
        ]
        found: dict[str, dict[str, int]] = {}
        for word, response in zip(words, self._multi(searches), strict=True):
            counts: dict[str, int] = {}
            for hit in response.get("hits", []):
                matched = set()
                for entry in (hit.get("highlight") or {}).values():
                    entries = entry if isinstance(entry, list) else [entry]
                    for item in entries:
                        tokens = (
                            item.get("matched_tokens", [])
                            if isinstance(item, dict)
                            else []
                        )
                        for token in tokens:
                            parts = token if isinstance(token, list) else [token]
                            for part in parts:
                                matched.update(spelling.typed_words(str(part)))
                for token in matched:
                    counts[token] = counts.get(token, 0) + 1
            found[word] = counts
        return found

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        return engine_embedded(index)

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        # Typesense's hybrid search needs the query text embedded by the
        # engine; with vectors from the application, sift fuses instead.
        query = spec.query
        return (
            isinstance(query, Hybrid)
            and isinstance(query.text, TextNode)
            and isinstance(query.vector, NearestText)
            and query.vector.field in engine_embedded(index)
            and not spec.sort
            and spec.after is None
        )

    def check(self) -> list[Issue]:
        try:
            self.client.operations.is_healthy()
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            return [
                Issue(
                    Level.WARNING,
                    f"Typesense at {', '.join(self.nodes)} is unreachable: {exc}",
                    id="sift.W010",
                )
            ]
        return []

    def close(self) -> None:
        self._client = None
        self._model_client = None
        self._async_clients.clear()
