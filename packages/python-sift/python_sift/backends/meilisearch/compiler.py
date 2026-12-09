"""Filters as Meilisearch filter expressions, text as its one query string."""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.hosted.numbers import NUMERIC_SHADOW, number
from python_sift.backends.hosted.text import plain_text, profile_parts
from python_sift.backends.meilisearch.schema import embedder
from python_sift.backends.meilisearch.values import (
    KEY_FIELD,
    Json,
    all_of,
    attribute,
    document_key,
    geo_field,
    literal,
)
from python_sift.exceptions import FieldError, UnsupportedFeature
from python_sift.query import syntax, typos
from python_sift.query.nodes import (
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
from python_sift.schema.fields import VectorField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

_COMPARISONS = {
    Comparison.GT: ">",
    Comparison.GTE: ">=",
    Comparison.LT: "<",
    Comparison.LTE: "<=",
}


class FilterCompiler(Compiler[str]):
    """Sift filter nodes as a Meilisearch filter expression."""

    def __init__(self, index: type["Index"], alias: str) -> None:
        self.index = index
        self.alias = alias

    def _value(self, name: str, value: Any) -> str:
        inner = self.index.get_field(name).element
        if inner.type_name in NUMERIC_SHADOW:
            return literal(number(inner, value))
        encoded = inner.to_json(value)
        if encoded == "":
            raise UnsupportedFeature(
                "filtering by the blank value ''",
                backend=self.alias,
                hint="Meilisearch doesn't index empty strings as filter values.",
            )
        return literal(encoded)

    def _geo(self, name: str) -> None:
        if name != geo_field(self.index):
            raise UnsupportedFeature(
                f"geo filters on {name!r}",
                backend=self.alias,
                hint="Meilisearch has one geo point per document: the first geo field.",
            )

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
        return " AND ".join(bounds) or f"{KEY_FIELD} EXISTS"

    @handles(Exists)
    def exists(self, node: Exists) -> str:
        name = node.field
        return f"NOT ({name} NOT EXISTS OR {name} IS NULL OR {name} IS EMPTY)"

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> str:
        return f"{node.field} STARTS WITH {literal(node.value)}"

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> str:
        self._geo(node.field)
        return f"_geoRadius({node.lat!r}, {node.lon!r}, {node.km * 1000!r})"

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> str:
        self._geo(node.field)
        # Top-right corner first, then bottom-left.
        return (
            f"_geoBoundingBox([{node.top!r}, {node.right!r}], "
            f"[{node.bottom!r}, {node.left!r}])"
        )

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> str:
        self._geo(node.field)
        corners = ", ".join(f"[{lat!r}, {lon!r}]" for lat, lon in node.points)
        return f"_geoPolygon({corners})"

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> str:
        if not node.ids:
            return f"{KEY_FIELD} NOT EXISTS"
        keys = ", ".join(literal(document_key(doc_id)) for doc_id in node.ids)
        return f"{KEY_FIELD} IN [{keys}]"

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
    if not isinstance(declared, VectorField):
        raise FieldError(f"{name!r} isn't a vector field.")
    if declared.similarity is not Similarity.COSINE:
        raise UnsupportedFeature(
            f"{declared.similarity} vectors",
            backend=alias,
            hint="Meilisearch compares vectors by cosine similarity only.",
        )


def _profile_query(node: Node) -> TextNode | None:
    """A profile mixing ways of matching as the one query Meilisearch takes:
    every field searched, the last word as a prefix if any field is matched
    as you type. Meilisearch always tolerates typos, and reads phrases as
    words here."""
    parts = profile_parts(node)
    if parts is None:
        return None
    fields = tuple(
        dict.fromkeys(
            boost
            for part in sorted(
                parts, key=lambda p: -max((b.boost for b in p.fields), default=1)
            )
            for boost in part.fields
        )
    )
    text = parts[0].text
    if any(isinstance(part, Autocomplete) for part in parts):
        return Autocomplete(text, fields=fields)
    prefix_last = any(isinstance(part, Match) and part.prefix_last for part in parts)
    return Match(text, fields=fields, prefix_last=prefix_last)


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
    for part in profile_parts(node) or (node,):
        if isinstance(part, Fuzzy) and part.typos not in (None, typos.for_index(index)):
            raise UnsupportedFeature(
                "typo rules for one search (Fuzzy(typos=...))",
                backend=alias,
                hint="Meilisearch keeps typo rules per index: set Meta.typos.",
            )
    node = _profile_query(node) or node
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
        # A trailing space stops Meilisearch from matching the last word as a prefix.
        end = "" if node.prefix_last and parsed.ends_in_word else " "
        return TextQuery(
            f"{syntax.to_string(parsed)}{end}", {**params, "matchingStrategy": strategy}
        )
    if isinstance(node, Phrase):
        return TextQuery(f'"{node.text.replace(chr(34), " ")}"', params)
    text = plain_text(node.text)
    if isinstance(node, Autocomplete):
        # The last word is matched as a prefix; every word must match.
        return TextQuery(text, {**params, "matchingStrategy": "all"})
    # "last" drops words from the end while too little is found: what any
    # word (OR) comes closest to here, and what relax=True asks for.
    every_word = (
        isinstance(node, Match) and node.operator is Operator.AND and not node.relax
    )
    strategy = "all" if every_word else "last"
    # A trailing space stops Meilisearch from matching the last word as a prefix.
    prefixed = isinstance(node, Fuzzy) or (isinstance(node, Match) and node.prefix_last)
    q = text if prefixed else f"{text} "
    return TextQuery(q, {**params, "matchingStrategy": strategy})
