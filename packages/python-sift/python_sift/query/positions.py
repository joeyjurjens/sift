"""Cursors on engines that can't continue after a hit's sort values: Typesense
for any order, Meilisearch and Typesense for an order by relevance.

There the hits' sort key is their position in the results, so the cursor
says "continue after the 40th hit", signed like any other. sift turns
it back into the pages that cover it and cuts the page from them. Cursors
then work as everywhere: ``next_cursor``, ``after()``, ``scan()``.

A position doesn't follow the data: a document added or removed above
it between two pages shifts the next page by one, which a sort key
would not.
"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.exceptions import InvalidCursor
from python_sift.query import cursor
from python_sift.query.sorting import SCORE, by_score

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

MARK = "@position"


def key(position: int) -> tuple[Any, ...]:
    return (MARK, position)


def position_of(found: Any) -> int | None:
    """The position a cursor's key holds, or None for a key of sort values."""
    if (
        isinstance(found, list | tuple)
        and len(found) == 2
        and found[0] == MARK
        and isinstance(found[1], int)
        and not isinstance(found[1], bool)
        and found[1] >= 0
    ):
        return found[1]
    return None


def needed(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    """Whether this search's cursors are positions on ``backend``."""
    features = backend.features
    by_relevance = (by_score(spec) and not spec.sort) or any(
        item.field == SCORE for item in spec.sort
    )
    return features.support(Feature.PAGINATION_CURSOR) is Support.EMULATED or (
        by_relevance
        and features.support(Feature.PAGINATION_CURSOR_BY_RELEVANCE) is Support.EMULATED
    )


def numbered[I: "Index"](results: "Results[I]", start: int) -> "Results[I]":
    """``results`` with each hit's position as its sort key."""
    return replace(
        results,
        hits=tuple(
            replace(hit, sort_key=key(start + offset))
            for offset, hit in enumerate(results.hits)
        ),
    )


def _plan(spec: "SearchSpec") -> tuple["SearchSpec", int, int]:
    position = position_of(spec.after)
    assert position is not None
    if spec.after_sort != cursor.sort_fingerprint(spec.sort, by_score(spec)):
        raise InvalidCursor("This cursor came from a search with another sort.")
    start = position + 1
    page, skip = divmod(start, spec.page_size)
    return replace(spec, after=None, after_sort="", page=page + 1), start, skip


def _cut[I: "Index"](
    spec: "SearchSpec", first: "Results[I]", more: "Results[I] | None", skip: int
) -> "Results[I]":
    hits = [*first.hits, *(more.hits if more is not None else ())]
    return replace(first, spec=spec, hits=tuple(hits[skip : skip + spec.page_size]))


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    plain, start, skip = _plan(spec)
    first = backend.execute(index, plain)
    more = (
        backend.execute(index, replace(plain, page=plain.page + 1, facets=()))
        if skip
        else None
    )
    return numbered(_cut(spec, first, more, skip), start)


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    plain, start, skip = _plan(spec)
    first = await backend.aexecute(index, plain)
    more = (
        await backend.aexecute(index, replace(plain, page=plain.page + 1, facets=()))
        if skip
        else None
    )
    return numbered(_cut(spec, first, more, skip), start)
