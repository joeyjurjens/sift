"""Query nodes and search specs as Elasticsearch-family request JSON."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.base.pinning import pin_score
from python_sift.backends.esfamily.mapping import (
    ID_FIELD,
    Json,
    autocomplete_names,
    native_variants,
)
from python_sift.display import highlight
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import ranking
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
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
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Range,
    SimilarTo,
    StartsWith,
    TextNode,
    ValueMatch,
    Within,
)
from python_sift.query.ranking import AnyBoost, DistanceBoost, ValueBoost
from python_sift.query.sorting import SCORE, by_score
from python_sift.query.typos import Typos
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

_RANGE_KEYS = {
    Comparison.GT: "gt",
    Comparison.GTE: "gte",
    Comparison.LT: "lt",
    Comparison.LTE: "lte",
}
MOST_PRECISE = 40_000
"""Up to about this many groups are counted near enough exactly, the most
Elasticsearch offers."""
# Stats of these types are read back from strings in these formats.
STAT_FORMATS = {"date": "yyyy-MM-dd", "datetime": "strict_date_time"}


def _each_word(text: str, fields: list[str]) -> Json:
    """Every whitespace-separated word of ``text``, each in any of ``fields``."""
    return bool_query(must=[_word(word, fields) for word in text.split()])


def _word(word: str, fields: list[str]) -> Json:
    """One word in any of ``fields``.

    A word the analyzer drops (a stopword) leaves no terms; ``zero_terms_query``
    keeps it from vetoing the whole search.
    """
    return {
        "multi_match": {
            "query": word,
            "fields": fields,
            "type": "most_fields",
            "operator": "and",
            "zero_terms_query": "all",
        }
    }


def bool_query(**clauses: list[Json]) -> Json:
    return {"bool": clauses}


class FilterCompiler(Compiler[Json]):
    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _value(self, name: str, value: Any) -> Any:
        return self.index.get_field(name).element.to_json(value)

    @handles(And)
    def and_(self, node: And) -> Json:
        return bool_query(filter=[self.compile(child) for child in node.children])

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
        return bool_query(must_not=[self.compile(node.child)])

    @handles(Compare)
    def compare(self, node: Compare) -> Json:
        value = self._value(node.field, node.value)
        if node.op is Comparison.EQ:
            return {"term": {node.field: value}}
        if node.op is Comparison.NE:
            # must_not keeps documents without the field, like the other backends.
            return bool_query(must_not=[{"term": {node.field: value}}])
        return {"range": {node.field: {_RANGE_KEYS[node.op]: value}}}

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Json:
        return {
            "terms": {node.field: [self._value(node.field, v) for v in node.values]}
        }

    @handles(Range)
    def range(self, node: Range) -> Json:
        node = node.for_type(self.index.get_field(node.field).element.type_name)
        bounds = {
            key: self._value(node.field, value)
            for key, value in (("gte", node.gte), ("lte", node.lte), ("lt", node.lt))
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


@dataclass(frozen=True)
class Boosted(Node):
    """``query``, or everything, rescored by ``rescore``: the search's
    boosts, below any pins so those keep their scores."""

    query: Node | None
    rescore: Callable[[Json], Json]


class TextCompiler(Compiler[Json]):
    """Text and vector queries. Engines subclass it for what they do their
    own way: vector queries, pinning."""

    def __init__(
        self,
        backend: str,
        default_fields: tuple[FieldBoost, ...],
        shingled: frozenset[str] = frozenset(),
        filters: list[Json] | None = None,
        typos: Typos | None = None,
    ) -> None:
        self.backend = backend
        self.default_fields = default_fields
        self.shingled = shingled
        self.filters = filters or []
        self.typos = typos
        """The index's typo rules, for searches without their own."""

    def query(self, spec: "SearchSpec") -> Json:
        """The request's ``query``: the spec's query, within its filters."""
        text = self.compile(spec.query) if spec.query is not None else None
        return bool_query(must=[text] if text is not None else [], filter=self.filters)

    @handles(Everything)
    def everything(self, node: Everything) -> Json:
        return {"match_all": {}}

    @handles(Boosted)
    def boosted(self, node: Boosted) -> Json:
        everything: Json = {"match_all": {}}
        query = self.compile(node.query) if node.query is not None else everything
        return node.rescore(query)

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Json:
        # Each pinned id matches on its own with a score above any real
        # relevance score, decreasing in pin order. The clauses' scores add
        # up, so the query leaves the pins out: what they score in it could
        # swap two of them.
        organic = bool_query(
            must=[self.compile(node.query)],
            must_not=[{"ids": {"values": list(node.ids)}}],
        )
        return {
            "bool": {
                "should": [
                    organic,
                    *(
                        {
                            "constant_score": {
                                "filter": {"ids": {"values": [doc_id]}},
                                "boost": pin_score(position),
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
        words = WORD.findall(node.text)
        if node.at_least is not None and words:
            return self._at_least(node, fields, words)
        if node.prefix_last and words:
            return self._prefix_last(node, fields, words)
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

    def _at_least(self, node: Match, fields: list[str], words: list[str]) -> Json:
        """Some of the words, each in any of the fields: one clause per
        word, so a word counts once wherever it's found."""
        clauses = [_word(word, fields) for word in words]
        if node.prefix_last:
            typing = {
                "multi_match": {
                    "query": words[-1],
                    "fields": fields,
                    "type": "bool_prefix",
                }
            }
            clauses[-1] = {
                "bool": {"should": [clauses[-1], typing], "minimum_should_match": 1}
            }
        return {
            "bool": {
                "should": clauses,
                "minimum_should_match": node.words_needed(len(words)),
            }
        }

    def _prefix_last(self, node: Match, fields: list[str], words: list[str]) -> Json:
        """The last word as a word or the start of one. A prefix query
        scores a constant, so a whole word, which matches both, ranks
        first."""
        *complete, typing = words
        prefix = {
            "multi_match": {"query": typing, "fields": fields, "type": "bool_prefix"}
        }
        if node.operator is Operator.AND:
            last = {
                "bool": {
                    "should": [_each_word(typing, fields), prefix],
                    "minimum_should_match": 1,
                }
            }
            before = _each_word(" ".join(complete), fields)["bool"]["must"]
            return bool_query(must=[*before, last])
        whole = {
            "multi_match": {
                "query": node.text,
                "fields": fields,
                "type": "most_fields",
                "operator": "or",
            }
        }
        return {"bool": {"should": [whole, prefix], "minimum_should_match": 1}}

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
                backend=self.backend,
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
        return bool_query(
            must=[*_each_word(" ".join(words[:-1]), plain)["bool"]["must"], last],
            should=[whole],
        )

    @handles(ValueMatch)
    def value_match(self, node: ValueMatch) -> Json:
        exact = {"term": {node.field: {"value": node.value, "boost": node.boost}}}
        if not node.prefix:
            return exact
        # A prefix query scores a constant: an equal value, which matches
        # both, ranks first.
        start = {"prefix": {node.field: {"value": node.value, "boost": node.boost}}}
        return {"bool": {"should": [exact, start], "minimum_should_match": 1}}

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
        rules = node.typos if node.typos is not None else self.typos
        fields = self._fields(node)
        if rules is None:
            return {
                "multi_match": {
                    "query": node.text,
                    "fields": fields,
                    "type": "most_fields",
                    "fuzziness": "AUTO",
                }
            }
        # The typos each word may have are sift's to decide (exact words,
        # digits), so each word is its own clause, any of them matching.
        words = rules.per_word(node.text)
        if not words:
            return {"match_none": {}}
        return {
            "bool": {
                "should": [
                    {
                        "multi_match": {
                            "query": word,
                            "fields": fields,
                            "type": "most_fields",
                            "fuzziness": edits,
                        }
                    }
                    for word, edits in words
                ],
                "minimum_should_match": 1,
            }
        }

    @handles(And)
    def and_(self, node: And) -> Json:
        return bool_query(must=[self.compile(child) for child in node.children])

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
        return bool_query(must_not=[self.compile(node.child)])


def build_body(
    index: type["Index"],
    spec: "SearchSpec",
    compiler: TextCompiler,
    filters: FilterCompiler,
) -> Json:
    """The search request body for a spec, before ``native()`` hooks."""
    body: Json = {
        "query": compiler.query(_with_boosts(spec, filters) if spec.boosts else spec),
        "from": (spec.page - 1) * spec.page_size,
        "size": spec.page_size,
        "track_total_hits": True,
        "track_scores": spec.query is not None or bool(spec.boosts),
    }
    selections = {
        facet.field: filters.compile(AnyOf(facet.field, facet.selected))
        for facet in spec.facets
        if isinstance(facet, TermsFacet) and facet.selected
    }
    if selections:
        # post_filter narrows hits without narrowing the aggregations, which
        # each apply the selections they should see themselves.
        body["post_filter"] = bool_query(filter=list(selections.values()))
    if spec.collapse is not None:
        body["collapse"] = {"field": spec.collapse}
        # The group count, within the facet selections like the hits.
        body.setdefault("aggs", {})["sift_groups"] = {
            "filter": bool_query(filter=list(selections.values())),
            "aggs": {
                "count": {
                    "cardinality": {
                        "field": spec.collapse,
                        "precision_threshold": MOST_PRECISE,
                    }
                }
            },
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


def may_lack(index: type["Index"], field: str) -> bool:
    """Whether documents can be without a value of ``field``."""
    declared = index.get_field(field)
    return declared.null or "." in field or declared.variant_of is not None


def apart(field: str, grouped: Json, plain: Json) -> list[Json]:
    """A collapsed request for the documents with a value of ``field``, and one
    for those without: Lucene would make a single group of these. As post
    filters, so that the nearest vectors stay the same and the second one
    counts facets over all matches."""
    exists: Json = {"exists": {"field": field}}
    grouped["aggs"] = {"sift_groups": grouped["aggs"]["sift_groups"]}
    for body, clause in ((grouped, exists), (plain, bool_query(must_not=[exists]))):
        own = [body["post_filter"]] if "post_filter" in body else []
        body["post_filter"] = bool_query(filter=[*own, clause])
    return [grouped, plain]


def _with_boosts(spec: "SearchSpec", filters: FilterCompiler) -> "SearchSpec":
    pins, query = ranking.without_pins(spec.query)
    rescore = _rescoring(spec.boosts, filters, scored=not ranking.unscored(query))
    boosted: Node = Boosted(query, rescore)
    return replace(spec, query=Pinned(pins, boosted) if pins else boosted)


def _rescoring(
    boosts: Iterable[AnyBoost], filters: FilterCompiler, *, scored: bool
) -> Callable[[Json], Json]:
    """The score x (1 + the sum of the boosts by value) x the factor of each
    condition that matches; without text the score counts as 1."""
    steps: list[Json] = []
    # A function without a filter always applies, so the first weight keeps
    # the score of a document that no boost touches.
    if values := [part for boost in ranking.by_value(boosts) for part in _boost(boost)]:
        steps.append({"functions": [{"weight": 1}, *values], "score_mode": "sum"})
    if conditions := [
        {"filter": filters.compile(boost.condition), "weight": boost.factor}
        for boost in ranking.by_condition(boosts)
    ]:
        step = {"functions": [{"weight": 1}, *conditions], "score_mode": "multiply"}
        if ranking.needs_cap(boosts):
            step["max_boost"] = ranking.MAX_MULTIPLIER
        steps.append(step)

    def rescore(query: Json) -> Json:
        mode = "multiply" if scored else "replace"
        for step in steps:
            query = {"function_score": {"query": query, **step, "boost_mode": mode}}
            mode = "multiply"
        return query

    return rescore


def _boost(boost: ValueBoost) -> Iterator[Json]:
    if isinstance(boost, DistanceBoost):
        yield {
            # Decay functions give missing fields the maximum score.
            "filter": {"exists": {"field": boost.field}},
            "exp": {
                boost.field: {
                    "origin": {"lat": boost.origin.lat, "lon": boost.origin.lon},
                    "scale": f"{boost.half_life_km}km",
                    "decay": 0.5,
                }
            },
            "weight": boost.weight,
        }
    elif boost.half_life is None:
        yield {
            # ln1p rejects negative inputs on Lucene.
            "filter": {"range": {boost.field: {"gt": 0}}},
            "field_value_factor": {
                "field": boost.field,
                "modifier": "ln1p",
                "missing": 0,
            },
            "weight": boost.weight,
        }
    else:
        # Native decay uses absolute distance and gives missing dates full
        # credit. Age is zero for future dates and undefined for missing ones.
        yield {
            "filter": {"range": {boost.field: {"gte": "now"}}},
            "weight": boost.weight,
        }
        yield {
            "filter": {"range": {boost.field: {"lt": "now"}}},
            "exp": {
                boost.field: {
                    "origin": "now",
                    "scale": f"{max(1, round(boost.half_life * 1000))}ms",
                    "decay": 0.5,
                }
            },
            "weight": boost.weight,
        }


def _highlight_field(index: type["Index"], spec: "SearchSpec", name: str) -> Json:
    """Per-field highlight settings.

    Prefixes (autocomplete's, a last word matched as one) are matched on a
    search_as_you_type field's hidden ``_index_prefix`` subfield, so
    highlighting must consider it too. Only for searches with prefixes: for
    others it would mark words that merely start with a search term.
    """
    autocompleting = spec.query is not None and any(
        isinstance(node, Autocomplete) or (isinstance(node, Match) and node.prefix_last)
        for node in spec.query.walk()
    )
    if autocompleting and name in autocomplete_names(index):
        return {"matched_fields": [name, f"{name}._index_prefix"]}
    return {}


_WORD_CHARACTERS = (
    "a-zA-Z0-9_"
    # Latin with accents, Greek, Cyrillic and the scripts after them, without
    # their few signs (the multiplication and division sign, the danda).
    "\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u0963\u0966-\u1fff"
    "\u2c00-\u2dff\u3040-\ud7ff\uf900-\ufaff"
)
"""What Lucene should see as part of a word. ``value_matches()`` checks the
values it finds; this keeps the wrong ones from filling the list."""


def word_prefix_pattern(prefix: str) -> str:
    """A Lucene regular expression for values with a word starting with
    ``prefix``, ignoring case (``include`` patterns have no flag for it)."""

    def char(c: str) -> str:
        # A lowercased prefix can also come from a titlecase letter, a
        # compatibility character, or a context-sensitive final sigma.
        extra = {"k": "K", "i": "İ", "θ": "ϴ", "ß": "ẞ", "ω": "Ω", "å": "Å"}
        variants = (c, c.upper(), c.title(), extra.get(c, ""))
        choices = "".join(dict.fromkeys(v for v in variants if len(v) == 1))
        if len(choices) > 1:
            return f"[{choices}]"
        return c if c.isalnum() else "\\" + c

    return f"(.*[^{_WORD_CHARACTERS}])?" + "".join(map(char, prefix.lower())) + ".*"


def _aggregation(
    index: type["Index"], facet: Facet, selections: dict[str, Json]
) -> Json:
    element = index.get_field(facet.field).element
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
    elif isinstance(facet, ConditionsFacet):
        filters = FilterCompiler(index)
        inner["values"] = {
            "filters": {
                "filters": {
                    f"c{n}": filters.compile(condition)
                    for n, condition in enumerate(facet.conditions)
                }
            }
        }
    elif isinstance(facet, RangeFacet):
        ranges = []
        for n, (lower, upper) in enumerate(facet.bounds_for(element.type_name)):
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
        if element.type_name in STAT_FORMATS:
            stats["format"] = STAT_FORMATS[element.type_name]
        inner["stats"] = {"stats": stats}
    return {"filter": bool_query(filter=active), "aggs": inner}
