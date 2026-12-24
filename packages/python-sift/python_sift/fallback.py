"""Try another query only when the original has no matches."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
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


def _empty[I: "Index"](search: Search[I], found: Results[I]) -> Steps[bool]:
    if found.hits or found.total:
        return False
    if found.total_is_exact:
        return True
    if found.spec.collapse is None:
        return False
    # Some engines only estimate group counts. Count documents with the
    # already rewritten spec, so even rules that depend on collapse hold.
    backend = search.get_backend()
    spec = replace(found.spec, collapse=None)
    checked: Results[I] = yield Call(
        lambda: backend.execute(found.index, spec),
        lambda: backend.aexecute(found.index, spec),
    )
    return checked.total_is_exact and not checked.total and not checked.hits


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
    if not (yield from _empty(search, original)):
        return initial
    if (
        spelling
        and original.query_text
        and search.get_backend().features.has(Feature.TEXT_SUGGEST)
    ):
        suggestion = yield from corrections.candidate(search, original.query_text)
        whole = original._as_typed(suggestion)
        if suggestion is not None and whole is not None:
            corrected = corrections.with_text(search, suggestion.text)
            found: Results[I] = yield Call(corrected.execute, corrected.aexecute)
            if found.hits:
                if (yield from corrections.borne_out(corrected, suggestion, found)):
                    return MatchResult(corrected, found, "spelling", whole)
            elif choices and not (yield from _empty(corrected, found)):
                return initial
    for name, query in choices:
        other = search.query(query)
        found = yield Call(other.execute, other.aexecute)
        if not (yield from _empty(other, found)):
            return MatchResult(other, found, name)
    return initial
