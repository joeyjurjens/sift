"""Curations: pin documents to the top of, or hide them from, chosen
queries and pages.

A curation applies to what was typed (its ``query``; empty for pages
nobody typed into, such as a category page) and, optionally, only where
the search is narrowed to a value (``when``: the category page's filter,
or a facet value the visitor ticked)."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sift.query.nodes import (
    And,
    AnyOf,
    Compare,
    Comparison,
    DocumentIds,
    Everything,
    Node,
    Not,
    Pinned,
    TextNode,
)
from sift.query.synonyms import words

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index


class MatchType(StrEnum):
    EXACT = "exact"
    """The query is exactly these words (case and punctuation aside)."""
    CONTAINS = "contains"
    """The query contains these words, in this order."""


@dataclass(frozen=True)
class Curation:
    query: str
    """The words it's for; empty: searches without text (a category page)."""
    match: MatchType = MatchType.EXACT
    pinned: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()
    when: tuple[str, str] | None = None
    """``(field, value)``: only where the search is narrowed to that value of
    the field, by a filter or a ticked facet value, e.g. ``("category",
    "shoes")`` for the shoe pages."""

    def matches(self, typed: tuple[str, ...]) -> bool:
        wanted = words(self.query)
        if not wanted or self.match is MatchType.EXACT:
            return typed == wanted
        return any(
            typed[i : i + len(wanted)] == wanted
            for i in range(len(typed) - len(wanted) + 1)
        )

    def applies(self, typed: tuple[str, ...], narrowed: set[tuple[str, str]]) -> bool:
        return self.matches(typed) and (self.when is None or self.when in narrowed)


def typed_words(spec: "SearchSpec") -> tuple[str, ...] | None:
    """The words a user typed: none for a search without text, None when the
    query is more than plain text (a curation doesn't guess at those)."""
    query = spec.query
    if query is None or isinstance(query, Everything):
        return ()
    return words(query.text) if isinstance(query, TextNode) else None


def narrowed_to(
    spec: "SearchSpec", index: "type[Index] | None" = None
) -> set[tuple[str, str]]:
    """The ``(field, value)`` pairs the search is narrowed to: equality and
    any-of filters (not under a negation or an or), and ticked facet values.
    Fields are named as declared, so a translated or per-group field's
    stored name (``category_nl``) counts as its own (``category``)."""
    found: set[tuple[str, str]] = set()
    for node in _required(spec.filters):
        if isinstance(node, Compare) and node.op is Comparison.EQ:
            found.add((_declared(index, node.field), str(node.value)))
        elif isinstance(node, AnyOf):
            found |= {(_declared(index, node.field), str(v)) for v in node.values}
    for facet in spec.facets:
        for value in getattr(facet, "selected", ()):
            found.add((_declared(index, facet.field), str(value)))
    return found


def _required(nodes: Iterable[Node]) -> Iterable[Node]:
    """The filters every hit passes: the given ones, and the parts of ands."""
    for node in nodes:
        if isinstance(node, And):
            yield from _required(node.children)
        else:
            yield node


def _declared(index: "type[Index] | None", name: str) -> str:
    if index is None:
        return name
    field = index.get_fields().get(name) or index._translated.get(name)
    if field is None:
        return name
    origin = field.translated_from or field.varies_from
    return origin[0] if origin else name


def apply(
    spec: "SearchSpec",
    curations: Iterable[Curation],
    index: "type[Index] | None" = None,
) -> "SearchSpec":
    """Apply the first curation that matches what was typed and where; one
    for a value's pages (``when``) before one for wherever the search is."""
    typed = typed_words(spec)
    if typed is None:
        return spec
    curations = sorted(curations, key=lambda c: c.when is None)
    narrowed = narrowed_to(spec, index) if any(c.when for c in curations) else set()
    for curation in curations:
        if not curation.applies(typed, narrowed):
            continue
        query: Node | None = spec.query
        if curation.pinned:
            query = Pinned(curation.pinned, query or Everything())
        filters = spec.filters
        if curation.hidden:
            filters = (*filters, Not(DocumentIds(curation.hidden)))
        return replace(spec, query=query, filters=filters)
    return spec


def use(curations: "Callable[[type[Index]], Iterable[Curation]]") -> None:
    """Apply ``curations(index)`` to every search, without Django."""
    from sift.query.rewrite import register_rewriter

    def rewriter(
        index: type["Index"], spec: "SearchSpec", backend: Any
    ) -> "SearchSpec":
        return apply(spec, curations(index), index)

    register_rewriter(rewriter)
