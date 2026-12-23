"""Keyword fields in text searches: matched by their whole value.

A text search reads words, but a keyword field holds one value: a code, a
reference, a postcode. When a profile (or the searchable fields) includes
a keyword field, the typed text is compared with the field's whole value
instead, after the field's normalizer, as stored: with
``Normalizer("lowercase", Remove(" -/"))``, "ab-12/3", "AB 123" and
"ab123" all find "AB-12/3". Matched as a prefix (``Matching.PREFIX``,
``Autocomplete``), "ab-1" finds every value that starts with "ab1", an
equal value first. Matched as words, a keyword field matches its exact
value only, also where the last word is still being typed
(``prefix_last``): "exact" means what it says, and a profile that wants
the start of a code says so.

The text node keeps its other fields; each keyword field becomes a
``ValueMatch`` beside it, their scores adding up. On engines that take one
query string for all fields (Meilisearch, Typesense), sift combines the
filtered values with the word matches.
"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.hosted import analysis
from python_sift.query.nodes import (
    Autocomplete,
    FieldBoost,
    Match,
    Node,
    Or,
    Phrase,
    TextNode,
    UserQuery,
    ValueMatch,
    transform,
)
from python_sift.schema.fields import KeywordField

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def whole_values(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    """``spec`` with keyword fields in text nodes matched by whole value."""
    if spec.query is None or not backend.features.has(Feature.TEXT_KEYWORD_VALUES):
        return spec
    fields = index.get_fields()
    keywords = {
        name
        for name, declared in fields.items()
        if isinstance(declared.element, KeywordField)
    }
    recipes = (
        analysis.fields(index) if backend.family in ("meilisearch", "typesense") else {}
    )
    if not keywords and not recipes:
        return spec

    def split(node: Node) -> Node:
        if (
            isinstance(node, Or)
            and backend.features.support(Feature.TEXT_KEYWORD_VALUES)
            is Support.EMULATED
            and any(isinstance(c, Or) for c in node.children)
        ):
            # A mixed profile can put a keyword beside each text group.
            # Combine the searches once, without cutting each group to a page.
            return Or(
                tuple(
                    part
                    for child in node.children
                    for part in (child.children if isinstance(child, Or) else (child,))
                )
            )
        # Typed syntax is parsed into words first (or read by the engine).
        if not isinstance(node, TextNode) or isinstance(node, UserQuery):
            return node
        read = node.fields or _default_fields(index, node)
        values = [boost for boost in read if boost.field in keywords]
        analyzed: list[Node] = []
        if isinstance(node, Match | Autocomplete | Phrase):
            analyzed = [
                analysis.Analyzed(node.text, (boost,), source=node)
                for boost in read
                if boost.field in recipes
            ]
        if not values and not analyzed:
            return node
        prefix = isinstance(node, Autocomplete)
        matches = [
            _value_match(fields[boost.field], boost, node.text, prefix=prefix)
            for boost in values
        ]
        rest = tuple(
            boost
            for boost in read
            if boost.field not in keywords and not (analyzed and boost.field in recipes)
        )
        parts: list[Node] = [replace(node, fields=rest)] if rest else []
        parts.extend(analyzed)
        parts.extend(matches)
        return Or(tuple(parts)) if len(parts) > 1 else parts[0]

    return replace(spec, query=transform(spec.query, split))


def _default_fields(index: type["Index"], node: TextNode) -> tuple[FieldBoost, ...]:
    if isinstance(node, Autocomplete):
        return index.autocomplete_fields()
    return index.searchable_fields()


def _value_match(
    declared: Any, boost: FieldBoost, text: str, *, prefix: bool
) -> ValueMatch:
    normalizer = getattr(declared.element, "normalizer", None)
    value = text.strip()
    if normalizer is not None:
        value = normalizer(value)
    # An empty prefix would match every value.
    return ValueMatch(
        boost.field, value, text=text, boost=boost.boost, prefix=prefix and bool(value)
    )
