"""Cursors on engines that can't continue after a hit's sort values: Typesense
for any order, Meilisearch for relevance, distance and pinned results.

There the hits' sort key is their position in the results, so the cursor
says "continue after the 40th hit", signed like any other. sift turns
it back into the pages that cover it and cuts the page from them. Cursors
then work as everywhere: ``next_cursor``, ``after()``, ``scan()``.

A position doesn't follow the data: a document added or removed above
it between two pages shifts the next page by one, which a sort key
would not.
"""

from dataclasses import replace
from math import gcd
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps
from python_sift.exceptions import InvalidCursor, UnsupportedFeature
from python_sift.query import cursor
from python_sift.query.nodes import Pinned
from python_sift.query.sorting import SCORE, by_score

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

MARK = "@position"


def key(position: int) -> tuple[Any, ...]:
    return (MARK, position)


def batch_size(size: int, limit: int) -> int:
    """Spread a bounded window over whole pages, leaving a small tail."""
    return limit // -(-limit // size)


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
    if backend.family == "meilisearch" and (
        isinstance(spec.query, Pinned)
        or any(item.origin is not None for item in spec.sort)
    ):
        return True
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


def page[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    position = position_of(spec.after)
    assert position is not None
    if spec.after_sort != cursor.sort_fingerprint(spec.sort, by_score(spec)):
        raise InvalidCursor("This cursor came from a search with another sort.")
    start = position + 1
    limit = backend.features.limits.max_total_hits
    size = spec.page_size
    first = None
    hits = []
    while len(hits) < spec.page_size:
        offset = start + len(hits)
        if limit and offset >= limit:
            raise UnsupportedFeature(f"results beyond {limit}", backend=backend.alias)
        if limit and (offset // size + 1) * size > limit:
            # A changed page size can put the cursor halfway through the
            # last full batch. Read that batch before the small tail.
            size = batch_size(size, limit)
            if (offset // size + 1) * size > limit:
                size = gcd(offset, limit)
        number, skip = divmod(offset, size)
        plain = replace(
            spec, after=None, after_sort="", page=number + 1, page_size=size
        )
        found: Results[I] = yield Call(
            lambda: backend.execute(index, plain),
            lambda: backend.aexecute(index, plain),
        )
        if first is None:
            first = found
        elif found.total != first.total:
            raise UnsupportedFeature("paging a changing ranking", backend=backend.alias)
        hits.extend(found.hits[skip : skip + spec.page_size - len(hits)])
        # A cursor between numbered pages may use only the first few hits
        # of the last batch, leaving the rest for another cursor.
        if found.total_is_exact and number * size + len(found.hits) >= found.total:
            break
        if len(found.hits) < size:
            if found.total_is_exact or (
                limit and number * size + len(found.hits) >= limit
            ):
                raise UnsupportedFeature(
                    "paging an incomplete ranking", backend=backend.alias
                )
            break
    assert first is not None
    if len({hit.id for hit in hits}) != len(hits):
        raise UnsupportedFeature("paging a changing ranking", backend=backend.alias)
    return numbered(replace(first, spec=spec, hits=tuple(hits)), start)
