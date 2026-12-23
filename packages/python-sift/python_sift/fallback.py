"""Try another query only when the original has no matches."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.query import corrections
from python_sift.query.nodes import Node
from python_sift.query.search import Search
from python_sift.query.spelling import Suggestion
from python_sift.results import Results

if TYPE_CHECKING:
    from python_sift.schema.index import Index


@dataclass(frozen=True)
class MatchResult[I: "Index"]:
    search: Search[I]
    results: Results[I]
    strategy: str
    suggestion: Suggestion | None = None


def first_match[I: "Index"](
    search: Search[I],
    alternatives: Mapping[str, Node] | None = None,
    *,
    spelling: bool = False,
) -> MatchResult[I]:
    """Try the original search, optionally its spelling correction, then
    named query nodes in order. Return the original if nothing matches.

    A correction counts when it finds more than pinned documents and each
    corrected word is in a document the search may show."""
    return run(_attempts(search, alternatives, spelling))


async def afirst_match[I: "Index"](
    search: Search[I],
    alternatives: Mapping[str, Node] | None = None,
    *,
    spelling: bool = False,
) -> MatchResult[I]:
    return await arun(_attempts(search, alternatives, spelling))


def _attempts[I: "Index"](
    search: Search[I], alternatives: Mapping[str, Node] | None, spelling: bool
) -> Steps[MatchResult[I]]:
    if search.spec.page != 1 or search.spec.after is not None or search.spec.snapshot:
        raise ValueError("Choose a fallback on the first page without a snapshot.")
    choices = tuple((alternatives or {}).items())
    for name, node in choices:
        if not name.strip() or name in {"original", "spelling"}:
            raise ValueError(
                "Give each fallback a name other than original or spelling."
            )
        if not isinstance(node, Node):
            raise TypeError("Each fallback must be a query node.")

    original: Results[I] = yield Call(search.execute, search.aexecute)
    search = corrections.remembered(search, original.index, original.alias)
    initial = MatchResult(search, original, "original")
    if original.hits or original.total or not original.total_is_exact:
        return initial
    if (
        spelling
        and original.query_text
        and search.get_backend().features.has(Feature.TEXT_SUGGEST)
    ):
        suggestion = yield from corrections.candidate(search, original.query_text)
        if suggestion is not None:
            corrected = corrections.with_text(search, suggestion.text)
            found: Results[I] = yield Call(corrected.execute, corrected.aexecute)
            if found.hits and (
                yield from corrections.borne_out(corrected, suggestion, found)
            ):
                typed = search._interpretation
                if typed is not None and typed.text == original.query_text:
                    suggestion = yield from typed.verified(search, suggestion)
                if suggestion is not None:
                    return MatchResult(corrected, found, "spelling", suggestion)
    for name, query in choices:
        other = search.query(query)
        found = yield Call(other.execute, other.aexecute)
        if found.hits or found.total or not found.total_is_exact:
            return MatchResult(other, found, name)
    return initial
