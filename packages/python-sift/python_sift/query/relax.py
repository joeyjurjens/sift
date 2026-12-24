"""Dropping words when nothing has them all (``Match(relax=True)``).

Meilisearch (``matchingStrategy: last``) and Typesense
(``drop_tokens_threshold``) do this in the engine unless sift counts the
words for ``at_least``. Everywhere else sift
does: when a search with every word (or ``at_least`` of them) finds
nothing, it searches again without the last word, until something is found
or one word is left. Each try is another search, and only searches that
find nothing pay for it.

Every relaxing ``Match`` in the query loses its last word together: a
profile searches the same typed text in several fields, so its parts stay
in step. The tries of a ``snapshot()`` search all read the same snapshot.
"""

from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.query import spacing
from python_sift.query.nodes import Match, Node, transform
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index


def relaxing(spec: "SearchSpec") -> bool:
    """Whether the search has a ``Match`` that drops words, and needs more
    than one of them."""
    if spec.query is None:
        return False
    return any(
        isinstance(node, Match)
        and node.relax
        and node.strict
        and len(WORD.findall(node.text)) > 1
        for node in spec.query.walk()
    )


def without_last_word(spec: "SearchSpec") -> "SearchSpec | None":
    """``spec`` with the last word of each relaxing ``Match`` dropped, or
    ``None`` when none has a word to spare."""
    assert spec.query is not None
    dropped = False

    def drop(node: Node) -> Node:
        nonlocal dropped
        if not (isinstance(node, Match) and node.relax and node.strict):
            return node
        found = list(WORD.finditer(node.text))
        if len(found) < 2:
            return node
        dropped = True
        return replace(node, text=node.text[: found[-1].start()].rstrip())

    query = transform(spec.query, drop)
    return replace(spec, query=query) if dropped else None


def settled(spec: "SearchSpec") -> "SearchSpec":
    """``spec`` with relaxing turned off, for the tries themselves."""
    assert spec.query is not None

    def off(node: Node) -> Node:
        return (
            spacing.expand(replace(node, relax=False))
            if isinstance(node, Match)
            else node
        )

    return replace(spec, query=transform(spec.query, off))


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return run(_search(backend, index, spec))


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return await arun(_search(backend, index, spec))


def _search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    given = snapshot = spec.snapshot
    try:
        while True:
            attempt = settled(spec)
            found: Results[I] = yield Call(
                lambda: backend.execute(index, attempt),
                lambda: backend.aexecute(index, attempt),
            )
            # Its id can change with every request; the next needs the latest.
            snapshot = found.spec.snapshot
            fewer = without_last_word(spec) if found.total == 0 else None
            if fewer is None:
                return found
            spec = replace(fewer, snapshot=snapshot)
    except GeneratorExit:
        # An abandoned coroutine can't wait on anything any more; the
        # snapshot expires after keep_alive.
        raise
    except BaseException as error:
        # No cursor reaches the caller to close a snapshot an earlier try
        # opened. One from the caller's cursor stays open for a retry.
        if given and given.id is None and snapshot and snapshot.id is not None:
            yield from backend.release_snapshot(snapshot, error)
        raise
