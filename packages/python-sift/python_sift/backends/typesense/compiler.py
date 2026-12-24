"""Filters as a Typesense ``filter_by`` expression, text as search parameters."""

import math
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.hosted import analysis
from python_sift.backends.hosted.numbers import NUMERIC_SHADOW, number, stored_number
from python_sift.backends.hosted.text import plain_text, profile_parts
from python_sift.backends.typesense import elements
from python_sift.backends.typesense.schema import VECTOR_DISTANCES, elements_name
from python_sift.backends.typesense.values import (
    GEO_PREFIX,
    PRESENT_FIELD,
    Json,
    attribute,
    filterable_id,
    id_literal,
    listable,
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
    StartsWith,
    TextNode,
    UserQuery,
    Within,
)
from python_sift.schema.fields import ListField, VectorField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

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
# Typesense reads the id "*" as every document.
NOTHING = "id:!=*"
VECTOR_EF = 100
"""How many candidates Typesense weighs to find the nearest vectors. Left to
itself it takes about as many as it returns, and then finds 86% of the nearest
20 among 100,000 vectors; with 100 it finds 99.7% as fast."""
EVERYTHING = "id:*"


def negate(node: Node, alias: str, index: type["Index"]) -> Node:
    """``Not(node)`` without the ``Not``: Typesense filters have no NOT operator."""
    if isinstance(node, Not):
        return node.child
    if isinstance(node, And):
        return Or(tuple(negate(child, alias, index) for child in node.children))
    if isinstance(node, Or):
        return And(tuple(negate(child, alias, index) for child in node.children))
    if (
        isinstance(node, Range)
        or isinstance(node, Compare)
        and node.op not in (Comparison.EQ, Comparison.NE)
    ) and isinstance(index.get_field(node.field), ListField):
        # A value outside the range doesn't rule out another value inside it.
        raise UnsupportedFeature(
            "excluding by a range or ordered comparison on a list", backend=alias
        )
    if isinstance(node, Compare):
        flipped = Compare(node.field, _OPPOSITE[node.op], node.value)
        if node.op in (Comparison.EQ, Comparison.NE):
            return flipped  # != already keeps documents without the field
        return Or((flipped, Not(Exists(node.field))))
    if isinstance(node, Range):
        node = node.for_type(index.get_field(node.field).element.type_name)
        parts: list[Node] = [Not(Exists(node.field))]
        if node.gte is not None:
            parts.append(Compare(node.field, Comparison.LT, node.gte))
        if node.lte is not None:
            parts.append(Compare(node.field, Comparison.GT, node.lte))
        if node.lt is not None:
            parts.append(Compare(node.field, Comparison.GTE, node.lt))
        return Or(tuple(parts))
    if isinstance(node, AnyOf | Exists | DocumentIds | StartsWith | analysis.Token):
        return Not(node)  # compiled directly
    if isinstance(node, Within):
        return Not(node)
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
        inner = self.index.get_field(name).element
        if inner.type_name in NUMERIC_SHADOW:
            return literal(number(inner, value))
        return literal(inner.to_json(value))

    def name_of(self, field: str) -> str:
        return attribute(self.index, field)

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
                return EVERYTHING
            return f"id:!=[{', '.join(id_literal(i) for i in child.ids)}]"
        if (
            isinstance(child, Within)
            and (compiled := self._by_keys(child, ":!=", EVERYTHING)) is not None
        ):
            return compiled
        if isinstance(child, Within):
            raise UnsupportedFeature(
                "excluding by match() with other conditions than equal values",
                backend=self.alias,
                hint="Typesense can't negate a filter on nested elements.",
            )
        if isinstance(child, AnyOf):
            return self._listed(child, ":!=", " && ") or EVERYTHING
        if isinstance(child, StartsWith | analysis.Token):
            return self.compile(child).replace(":=", ":!=", 1)
        return self.compile(negate(child, self.alias, self.index))

    def _by_keys(self, node: Within, symbol: str, none: str) -> str | None:
        """A condition on one element as a filter on the stored combinations
        of its values, or None when they can't answer it."""
        fields = elements.combined(self.index).get(node.path)
        keys = elements.wanted(fields, node.path, node.child) if fields else None
        if fields is None or keys is None:
            return None
        if not keys:
            return none
        name = elements.attribute(node.path, fields)
        return f"{name}{symbol}[{', '.join(keys)}]"

    @handles(Within)
    def within(self, node: Within) -> str:
        if (compiled := self._by_keys(node, ":=", NOTHING)) is not None:
            return compiled
        scoped = ElementFilterCompiler(self.index, self.alias, node.path)
        return f"{elements_name(node.path)}.{{{scoped.compile(node.child)}}}"

    @handles(analysis.Token)
    def token(self, node: analysis.Token) -> str:
        name = analysis.attribute(node.field)
        value = literal(analysis.key(node.value, prefix=node.prefix))
        return f"{name}:={value}{'*' if node.prefix else ''}"

    @handles(Compare)
    def compare(self, node: Compare) -> str:
        name = self.name_of(node.field)
        return f"{name}{_SYMBOLS[node.op]}{self._value(node.field, node.value)}"

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> str:
        return self._listed(node, ":=", " || ") or NOTHING

    def _listed(self, node: AnyOf, symbol: str, joint: str) -> str:
        """All values in one comparison: Typesense takes a limited number."""
        name = self.name_of(node.field)
        listed = [self._value(node.field, value) for value in node.values]
        # Values a list would misread are compared one by one.
        clauses = [f"{name}{symbol}{value}" for value in listed if not listable(value)]
        if listed := [value for value in listed if listable(value)]:
            clauses.insert(0, f"{name}{symbol}[{', '.join(listed)}]")
        return joint.join(f"({clause})" for clause in clauses)

    @handles(Range)
    def range(self, node: Range) -> str:
        name = self.name_of(node.field)
        declared = self.index.get_field(node.field)
        node = node.for_type(declared.element.type_name)
        if (
            isinstance(declared, ListField)
            and node.gte is not None
            and (node.lte is not None or node.lt is not None)
            and not isinstance(self, ElementFilterCompiler)
        ):
            # One value between both: apart, two values could each meet one.
            inner = declared.element
            if node.lt is not None:
                return self.span(
                    node.field,
                    stored_number(inner, node.gte),
                    stored_number(inner, node.lt),
                )
            return f"{name}:[{self._value(node.field, node.gte)}..{self._value(node.field, node.lte)}]"
        bounds = [
            f"{name}{symbol}{self._value(node.field, value)}"
            for symbol, value in ((":>=", node.gte), (":<=", node.lte), (":<", node.lt))
            if value is not None
        ]
        return " && ".join(bounds) or EVERYTHING

    def span(self, field: str, lower: float | None, upper: float | None) -> str:
        """One stored number from ``lower`` up to, not including, ``upper``."""
        name = attribute(self.index, field)
        whole = self.index.get_field(field).element.type_name not in (
            "decimal",
            "float",
        )

        def number(value: float) -> str:
            return literal(math.ceil(value) if whole else float(value))

        if lower is not None and upper is not None:
            last = math.ceil(upper) - 1 if whole else math.nextafter(upper, -math.inf)
            return f"{name}:[{number(lower)}..{number(last)}]"
        if lower is not None:
            return f"{name}:>={number(lower)}"
        if upper is not None:
            return f"{name}:<{number(upper)}"
        return self.exists(Exists(field))

    @handles(Exists)
    def exists(self, node: Exists) -> str:
        return f"{PRESENT_FIELD}:={literal(node.field)}"

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> str:
        # Quoted, so the prefix can't end the clause and start another.
        return f"{node.field}:={literal(node.value)}*"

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
            return NOTHING
        return f"id:=[{', '.join(id_literal(i) for i in node.ids)}]"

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

    def _value(self, name: str, value: Any) -> str:
        compiled = super()._value(name, value)
        if "{" in compiled or "}" in compiled:
            # Typesense finds the end of a nested filter by its first "}",
            # inside backticks or not.
            raise self.refuse("values containing braces")
        return compiled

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


def text_params(
    index: type["Index"], node: Node | None, alias: str, vector_ef: int = VECTOR_EF
) -> Json:
    """Search parameters for a spec's text query."""
    if node is None or isinstance(node, Everything):
        return {"q": "*", "query_by": _query_by(index.searchable_fields())}
    if isinstance(node, Pinned):
        if any("," in doc_id or not filterable_id(doc_id) for doc_id in node.ids):
            raise UnsupportedFeature(
                "pinning ids that are blank or '*', contain ',' or backticks, start "
                "or end with a space or end with a backslash",
                backend=alias,
                hint="Typesense's pinned_hits splits on commas and trims spaces, "
                "and sift finds the pinned documents with an id filter first.",
            )
        pins = ",".join(f"{doc_id}:{n}" for n, doc_id in enumerate(node.ids, 1))
        return {
            **text_params(index, node.query, alias, vector_ef),
            "pinned_hits": pins,
            "filter_curated_hits": True,
        }
    if isinstance(node, NearestText):
        # Typesense embeds the query with the field's model: a semantic search.
        return {
            "q": node.text,
            "query_by": node.field,
            "vector_query": f"{node.field}:([], k:{node.k}, ef:{vector_ef})",
            "exclude_fields": node.field,
            "prefix": "false",
        }
    if isinstance(node, Hybrid):
        # Typesense's hybrid search: keywords and the embedded query, fused
        # with alpha as the vector side's weight.
        text = text_params(index, node.text, alias, vector_ef)
        field = node.vector.field
        text["query_by"] = f"{text['query_by']},{field}"
        if "query_by_weights" in text:
            text["query_by_weights"] = f"{text['query_by_weights']},10"
        text["vector_query"] = (
            f"{field}:([], alpha:{node.semantic_ratio!r}, ef:{vector_ef})"
        )
        text["exclude_fields"] = field
        return text
    if isinstance(node, Nearest):
        declared = index.get_field(node.field)
        if not isinstance(declared, VectorField):
            raise FieldError(f"{node.field!r} isn't a vector field.")
        if declared.similarity not in VECTOR_DISTANCES:
            raise UnsupportedFeature(
                f"{declared.similarity} vectors",
                backend=alias,
                hint="Typesense compares vectors by cosine or inner product.",
            )
        values = ",".join(repr(x) for x in node.vector)
        return {
            "q": "*",
            "vector_query": f"{node.field}:([{values}], k:{node.k}, ef:{vector_ef})",
            "exclude_fields": node.field,
        }
    mixed = _profile_params(node)
    if mixed is not None:
        fuzzy = next(
            (p for p in profile_parts(node) or () if isinstance(p, Fuzzy)), None
        )
        forgiving = mixed.pop("forgiving")
        if fuzzy is not None:
            found = _typo_params(typos.for_search(index, fuzzy), alias)
            # Only the fields matched despite typos forgive them.
            most = found.pop("num_typos")
            mixed.update(found)
            mixed["num_typos"] = ",".join(str(most if on else 0) for on in forgiving)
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
    params: Json = {"q": plain_text(node.text), **_weighted(fields)}
    if isinstance(node, Match) and node.split_join:
        params["split_join_tokens"] = "always"
    if isinstance(node, UserQuery):
        parsed = syntax.parse(node.text)
        # Typesense reads quotes and -exclusions itself; "or" it can't, so
        # such queries let words drop instead of requiring all of them.
        prefix = node.prefix_last and parsed.ends_in_word
        params.update(
            q=syntax.to_string(parsed) or "*", prefix="true" if prefix else "false"
        )
        if not parsed.has_or:
            params["drop_tokens_threshold"] = 0
        return params
    if isinstance(node, Phrase):
        params["q"] = f'"{node.text.replace(chr(34), " ")}"'
    elif isinstance(node, Autocomplete):
        params.update(prefix=",".join(["true"] * len(fields)), drop_tokens_threshold=0)
    elif isinstance(node, Match) and node.prefix_last:
        params["prefix"] = "true"
        if node.operator is Operator.AND and not node.relax:
            params["drop_tokens_threshold"] = 0
    else:
        params["prefix"] = "false"
        if isinstance(node, Fuzzy):
            params.update(_typo_params(typos.for_search(index, node), alias))
        elif (
            isinstance(node, Match) and node.operator is Operator.AND and not node.relax
        ):
            # Every word; with relax, Typesense's default drops words from
            # the end (drop_tokens_threshold 1) when nothing has them all.
            params["drop_tokens_threshold"] = 0
    return params


def _typo_params(rules: typos.Typos | None, alias: str) -> Json:
    """Typesense's typo settings for a search that forgives typos: its
    own (two, from 4 and 7 letters) without rules."""
    found: Json = {"typo_tokens_threshold": 100}
    if rules is None:
        return {**found, "num_typos": 2}
    if rules.exact:
        raise UnsupportedFeature(
            "words kept exact in typo rules (Typos(exact=...))",
            backend=alias,
            hint="Typesense forgives typos by word length only.",
        )
    return {
        **found,
        "num_typos": 1 if rules.two_from is None else 2,
        "min_len_1typo": rules.one_from,
        "min_len_2typo": rules.two_from or rules.one_from,
        "enable_typos_for_numerical_tokens": rules.numbers,
        "enable_typos_for_alpha_numerical_tokens": rules.numbers,
    }


def _profile_params(node: Node) -> Json | None:
    """A profile mixing ways of matching as one Typesense query: each field
    matched as a prefix or not (``prefix`` per field) and with its weight;
    ``forgiving`` says per field whether it's matched despite typos, for
    the caller to drop. Phrases are read as words here."""
    parts = profile_parts(node)
    if parts is None:
        return None
    fields: list[FieldBoost] = []
    prefix: list[str] = []
    forgiving: list[bool] = []
    for part in parts:
        for boost in part.fields:
            if boost.field in (f.field for f in fields):
                continue
            fields.append(boost)
            prefixed = isinstance(part, Autocomplete) or (
                isinstance(part, Match) and part.prefix_last
            )
            prefix.append("true" if prefixed else "false")
            forgiving.append(isinstance(part, Fuzzy))
    if not fields:
        return None
    return {
        "q": plain_text(parts[0].text),
        **(
            {"split_join_tokens": "always"}
            if any(isinstance(p, Match) and p.split_join for p in parts)
            else {}
        ),
        **_weighted(tuple(fields)),
        "prefix": ",".join(prefix),
        "forgiving": forgiving,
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
