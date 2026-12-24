"""Query nodes as the JSON Query DSL, with edismax for text."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.base.pinning import pin_score
from python_sift.backends.solr.schema import (
    NEST_PATH,
    POLYGON_PREFIX,
    ROOTS,
    element_field,
)
from python_sift.backends.solr.values import (
    Json,
    escape,
    literal,
    quoted,
    solr_name,
    solr_value,
)
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import ranking, syntax, typos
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
    Match,
    Nearest,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Range,
    StartsWith,
    TextNode,
    UserQuery,
    ValueMatch,
    Within,
)
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.schema.index import Index

MATCH_ALL: Json = {"lucene": {"query": "*:*"}}
MATCH_NONE: Json = {"lucene": {"query": "-*:*"}}
TERMS_SEPARATOR = "\x00"
"""Splits values for the terms parser; values containing it are refused."""


class FilterCompiler(Compiler[Json]):
    """Filter nodes as JSON Query DSL objects."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def name(self, field: str) -> str:
        return solr_name(field)

    def _bound(self, name: str, value: Any) -> str:
        return literal(self.index.get_field(name), value)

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
            value = str(solr_value(self.index.get_field(node.field), node.value))
            return {"term": {"f": field, "query": value}}
        if node.op is Comparison.NE:
            # Missing values count as "not equal", as in the search engines.
            return self.not_(Not(Compare(node.field, Comparison.EQ, node.value)))
        bound = self._bound(node.field, node.value)
        if bound == '""':
            return self._empty_bound(node)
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
        declared = self.index.get_field(node.field)
        # One terms query, not a clause per value: Solr caps boolean clauses.
        return self._terms(
            self.name(node.field),
            [str(solr_value(declared, value)) for value in node.values],
        )

    @handles(Range)
    def range(self, node: Range) -> Json:
        if node.lt is not None or (
            node.gte is not None
            and node.lte is not None
            and self.index.get_field(node.field).element.type_name != "keyword"
        ):
            lower = "*" if node.gte is None else self._bound(node.field, node.gte)
            upper = self._bound(
                node.field, node.lt if node.lt is not None else node.lte
            )
            end = "}" if node.lt is not None else "]"
            return {
                "lucene": {"query": f"{self.name(node.field)}:[{lower} TO {upper}{end}"}
            }
        bounds = [
            Compare(node.field, op, value)
            for op, value in ((Comparison.GTE, node.gte), (Comparison.LTE, node.lte))
            if value is not None
        ]
        if not bounds:
            return self.exists(Exists(node.field))
        # A bound each: a quoted bound ending in a backslash would otherwise
        # run on into the next one.
        return self.and_(And(tuple(bounds)))

    def _empty_bound(self, node: Compare) -> Json:
        """A comparison with the empty string, which Lucene's range syntax
        can't quote: every value sorts after it."""
        equal = {"term": {"f": self.name(node.field), "query": ""}}
        exists = self.exists(Exists(node.field))
        return {
            Comparison.GTE: exists,
            Comparison.GT: {"bool": {"must": [exists], "must_not": [equal]}},
            Comparison.LTE: equal,
            Comparison.LT: MATCH_NONE,
        }[node.op]

    def _terms(self, field: str, values: list[str]) -> Json:
        if any(TERMS_SEPARATOR in value for value in values):
            raise UnsupportedFeature("values containing NUL characters", backend="solr")
        if values == [""]:
            # The terms parser reads an empty query as no values at all.
            return {"term": {"f": field, "query": ""}}
        return {
            "terms": {
                "f": field,
                "query": TERMS_SEPARATOR.join(values),
                "separator": TERMS_SEPARATOR,
            }
        }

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
        return self._terms("id", list(node.ids))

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


@dataclass(frozen=True)
class Boosted(Node):
    """``query``, or everything, with its score multiplied by the function
    query ``factor``: the search's boosts, below any pins so those keep
    their scores."""

    query: Node | None
    factor: str


class TextCompiler(Compiler[Any]):
    """Text nodes as edismax queries, combined with the JSON Query DSL."""

    def __init__(self, index: type["Index"], prefilter: str | None = None) -> None:
        self.index = index
        self.prefilter = prefilter
        """The request parameter holding the search's filters, for a vector
        query inside another query."""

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
        if not node.text.strip():
            return MATCH_NONE  # edismax parses blank text as no query at all
        op = "AND" if node.operator is Operator.AND else "OR"
        words = list(WORD.finditer(node.text))
        if not node.prefix_last or not words:
            query = escape(node.text)
        else:
            # The last word as a word or a prefix. A prefix query scores a
            # constant, so a whole word, which matches both, ranks first.
            before, typing = node.text[: words[-1].start()], escape(words[-1].group())
            query = f"{escape(before)} ({typing} OR {typing}*)"
        found = self._edismax(query, node.fields, op)
        if node.at_least is not None and words:
            # mm counts the query's clauses: one per word, each over every field.
            found["edismax"]["mm"] = str(node.words_needed(len(words)))
        return found

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Json:
        if not node.text.strip():
            return MATCH_NONE
        return self._edismax(quoted(node.text), node.fields, "AND")

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> Json:
        rules = typos.for_search(self.index, node)
        # Solr forgives up to two typos; by length, as Elasticsearch does
        # (AUTO), unless the index or the search has its own rules.
        per_word = (rules or typos.AUTO).per_word(node.text)
        words = " ".join(
            f"{escape(word)}~{edits}" if edits else escape(word)
            for word, edits in per_word
        )
        if not words:
            return MATCH_NONE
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

    @handles(ValueMatch)
    def value_match(self, node: ValueMatch) -> Json:
        field = solr_name(node.field)

        def boosted(query: Json, boost: float) -> Json:
            return {"boost": {"query": query, "b": repr(float(boost))}}

        exact = boosted({"term": {"f": field, "query": node.value}}, node.boost)
        if not node.prefix:
            return exact
        # A prefix query scores a constant: an equal value, which matches
        # both, ranks first.
        start = boosted({"prefix": {"f": field, "query": node.value}}, node.boost / 2)
        return {"bool": {"should": [exact, start]}}

    @handles(UserQuery)
    def user_query(self, node: UserQuery) -> Json:
        parsed = syntax.parse(node.text)
        typing = (
            parsed.groups[-1][-1] if node.prefix_last and parsed.ends_in_word else None
        )

        def part(item: syntax.Item) -> str:
            if item.phrase:
                return quoted(" ".join(item.words))
            if item is typing:
                word = escape(item.words[0])
                return f"({word} OR {word}*)"
            return "(" + " AND ".join(escape(word) for word in item.words) + ")"

        # Every group is required; the items of a group are alternatives.
        groups = []
        for group in parsed.groups:
            parts = [part(item) for item in group]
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

    @handles(Boosted)
    def boosted(self, node: Boosted) -> Json:
        query = self.compile(node.query) if node.query is not None else "*:*"
        if isinstance(node.query, And | Or) and ranking.unscored(node.query):
            # Clauses that only leave documents out would each add a score.
            query = {"bool": {"must": [MATCH_ALL], "filter": [query]}}
        return {"boost": {"query": query, "b": node.factor}}

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Json:
        # Each pinned id matches on its own with a constant score above any
        # relevance score, decreasing in pin order. The clauses' scores add
        # up, so the query leaves the pins out: what they score in it could
        # swap two of them.
        pinned = FilterCompiler(self.index).compile(DocumentIds(node.ids))
        organic = {"bool": {"must": [self.compile(node.query)], "must_not": [pinned]}}
        pins = [
            {"lucene": {"query": f"id:{quoted(doc_id)}^={pin_score(n):.0f}"}}
            for n, doc_id in enumerate(node.ids)
        ]
        return {"bool": {"should": [organic, *pins]}}

    @handles(Nearest)
    def nearest(self, node: Nearest) -> str:
        vector = ",".join(repr(x) for x in node.vector)
        # A plain string, so the knn parser is the main query: Solr then
        # applies the filters before picking the k nearest. Inside another
        # query it only applies those it's given.
        filtered = f" preFilter=${self.prefilter}" if self.prefilter else ""
        return f"{{!knn f={solr_name(node.field)} topK={node.k}{filtered}}}[{vector}]"
