"""Curations: pin documents to the top of, or hide them from, chosen queries."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sift.query.nodes import DocumentIds, Not, Pinned, TextNode
from sift.query.synonyms import words

if TYPE_CHECKING:
    from sift.index import Index
    from sift.query.search import SearchSpec


class MatchType(StrEnum):
    EXACT = "exact"
    """The query is exactly these words (case and punctuation aside)."""
    CONTAINS = "contains"
    """The query contains these words, in this order."""


@dataclass(frozen=True)
class Curation:
    query: str
    match: MatchType = MatchType.EXACT
    pinned: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()

    def matches(self, typed: tuple[str, ...]) -> bool:
        wanted = words(self.query)
        if not wanted:
            return False
        if self.match is MatchType.EXACT:
            return typed == wanted
        return any(
            typed[i : i + len(wanted)] == wanted
            for i in range(len(typed) - len(wanted) + 1)
        )


def typed_words(spec: "SearchSpec") -> tuple[str, ...] | None:
    """The words a user typed, when the search is a plain text query."""
    query = spec.query
    return words(query.text) if isinstance(query, TextNode) else None


def apply(spec: "SearchSpec", curations: Iterable[Curation]) -> "SearchSpec":
    """Apply the first curation whose query matches what was typed."""
    typed = typed_words(spec)
    if not typed or spec.query is None:
        return spec
    for curation in curations:
        if curation.matches(typed):
            query = (
                Pinned(curation.pinned, spec.query) if curation.pinned else spec.query
            )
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
        return apply(spec, curations(index))

    register_rewriter(rewriter)
