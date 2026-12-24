"""Hybrid search by reciprocal rank fusion (RRF), on any backend.

A hybrid search runs its text query and its vector query as two searches
with the same filters, then ranks every document by
``(1 - ratio) / (K + text rank) + ratio / (K + vector rank)``
(``python_sift.query.fusion``). RRF only uses positions, so the engines'
incomparable score scales don't matter. Hybrid searches rank by relevance
and page by number: ``Search`` refuses ``order_by()`` and ``after()`` on
them.

The first ``WINDOW`` text hits and the ``k`` nearest vectors are fused. A
rank further down adds next to nothing to a score, so the text matches below
the window follow in their own order, found by the same text search without
the documents already ranked. Every page takes at most two rounds of
requests, and ``total`` is exact. Facets and highlights come from the text
side.
"""

import math
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Steps, arun, lockstep, run
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.query import fusion
from python_sift.query.facets import selection_filters
from python_sift.query.nodes import (
    AnyOf,
    Compare,
    Comparison,
    DocumentIds,
    Hybrid,
    Node,
    Not,
    Pinned,
)
from python_sift.results import Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def find_hybrid(spec: "SearchSpec") -> tuple[Hybrid, tuple[str, ...]] | None:
    """The spec's hybrid query and any ids pinned on top of it."""
    query = spec.query
    if isinstance(query, Pinned) and isinstance(query.query, Hybrid):
        return query.query, query.ids
    if isinstance(query, Hybrid):
        return query, ()
    return None


def single_side(spec: "SearchSpec") -> "SearchSpec":
    """Zero weight excludes a ranking's candidates as well as its scores."""
    found = find_hybrid(spec)
    if found is None:
        return spec
    query, pins = found
    if query.semantic_ratio not in (0, 1):
        return spec
    side = query.vector if query.semantic_ratio else query.text
    return replace(spec, query=Pinned(pins, side) if pins else side)


def check_hybrid(spec: "SearchSpec") -> None:
    """Refuse what a hybrid search can't do, where the search is built
    rather than when it runs."""
    if find_hybrid(spec) is None:
        return
    if spec.sort:
        raise InvalidSearch(
            "Hybrid searches rank by relevance; drop order_by(), or search "
            "text or vectors alone to sort."
        )
    if spec.after is not None:
        raise InvalidSearch(
            "Hybrid searches page by number, not by cursor; use page() "
            "instead of after()."
        )


WINDOW = 250
"""Text hits ranked together with the vector hits."""
MAX_HITS = 10_000


def split(spec: "SearchSpec", batch: int) -> tuple["SearchSpec", "SearchSpec"]:
    found = find_hybrid(spec)
    assert found is not None
    hybrid, pins = found
    if spec.collapse is not None:
        fields = spec.fields
        if fields is not None and spec.collapse not in fields:
            fields = (*fields, spec.collapse)
        spec = replace(spec, collapse=None, fields=fields)
    text_query = Pinned(pins, hybrid.text) if pins else hybrid.text
    text = replace(spec, query=text_query, page=1, page_size=batch)
    vector = replace(
        spec,
        query=hybrid.vector,
        page=1,
        page_size=min(batch, hybrid.vector.k),
        filters=(*spec.filters, *selection_filters(spec.facets)),
        facets=(),
        highlight=(),
    )
    return text, vector


def collapsed[I: "Index"](
    backend: "BaseBackend", hits: Iterable[Hit[I]], field: str
) -> list[Hit[I]]:
    """The first hit of each value of ``field``; without one, a hit is its
    own group."""
    groups: dict[tuple[Any, str | None], Hit[I]] = {}
    for hit in hits:
        value = backend.bucket_identity(hit.doc._data.get(field))
        groups.setdefault((value, hit.id if value is None else None), hit)
    return list(groups.values())


def fuse[I: "Index"](
    backend: "BaseBackend", spec: "SearchSpec", text: "Results[I]", vector: "Results[I]"
) -> list[Hit[I]]:
    """The hits of both searches in their fused order, pins first."""
    found = find_hybrid(spec)
    assert found is not None
    hybrid, pins = found
    ratio = hybrid.semantic_ratio
    scores: dict[str, float] = {}
    hits: dict[str, Hit[I]] = {}
    for hit, score in fusion.ranked(text.hits, 1 - ratio):
        scores[hit.id] = score
        hits[hit.id] = hit
    for hit, score in fusion.ranked(vector.hits, ratio):
        scores[hit.id] = scores.get(hit.id, 0.0) + score
        hits.setdefault(hit.id, hit)
    pinned = {doc_id: position for position, doc_id in enumerate(dict.fromkeys(pins))}
    ordered = [
        replace(hits[key], score=scores[key], sort_key=None)
        for key in sorted(
            scores,
            key=lambda doc_id: (pinned.get(doc_id, len(pinned)), -scores[doc_id]),
        )
    ]
    if spec.collapse is not None:
        return collapsed(backend, ordered, spec.collapse)
    return ordered


def without_groups(
    backend: "BaseBackend", index: type["Index"], field: str, values: Iterable[Any]
) -> tuple[Node, ...]:
    """Filters that leave out the groups of ``values``. One condition for all
    of them: engines take a limited number. A missing value is no group, nor
    is a blank one that the engine can't filter by."""
    groups = tuple(
        value
        for value in dict.fromkeys(values)
        if value is not None
        and backend.can_filter(index, Compare(field, Comparison.EQ, value))
    )
    return (Not(AnyOf(field, groups)),) if groups else ()


def _below[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    text: "SearchSpec",
    spec: "SearchSpec",
    ranked: list[Hit[I]],
    seen: set[str],
) -> "SearchSpec":
    """The text search without the documents, or groups, already ranked."""
    query = text.query.query if isinstance(text.query, Pinned) else text.query
    left_out: list[Node] = [Not(DocumentIds(tuple(sorted(seen))))]
    if spec.collapse is not None:
        values = (hit.doc._data.get(spec.collapse) for hit in ranked)
        left_out += without_groups(backend, index, spec.collapse, values)
    return replace(
        text,
        query=query,
        filters=(*text.filters, *selection_filters(text.facets), *left_out),
        facets=(),
        collapse=spec.collapse,
        native=(*text.native, backend.keeping(index, left_out)) if text.native else (),
        page_size=spec.page_size,
    )


def execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return run(_search(backend, index, spec))


async def aexecute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> "Results[I]":
    return await arun(_search(backend, index, spec))


def window(backend: "BaseBackend") -> tuple[int, int]:
    """The page size a whole ranking is read in, and the hits it can reach."""
    limits = backend.features.limits
    limit = min(MAX_HITS, limits.max_total_hits or MAX_HITS)
    batch = limits.page_size(min(250, limit))
    return limit // -(-limit // batch), limit


def _search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    batch, limit = window(backend)
    text, vector = split(spec, min(batch, WINDOW))
    hybrid = find_hybrid(spec)
    assert hybrid is not None
    # Pins lead the text hits, on top of those ranked together.
    wanted = min(limit, WINDOW + len(hybrid[1]))
    text = replace(text, page_size=backend.features.limits.page_size(wanted))
    leading = range(1, -(-wanted // text.page_size) + 1)
    k = hybrid[0].vector.k

    near, words, *more = yield from lockstep(
        backend._search_steps(index, one)
        for one in (vector, *(replace(text, page=n) for n in leading))
    )
    if more:
        words = replace(
            words, hits=(*words.hits, *(hit for page in more for hit in page))
        )
    near = yield from collect(backend, index, vector, near, k, limit)
    ranked = fuse(backend, spec, words, near)
    total, exact = len(ranked), words.total_is_exact and near.total_is_exact
    start, size = (spec.page - 1) * spec.page_size, spec.page_size
    hits = ranked[start : start + size]
    if len(words.hits) < words.total:
        seen = {hit.id for hit in (*words.hits, *near.hits)}
        # With the words the search ended up with, if it dropped any.
        settled = replace(text, query=words.spec.query)
        rest = _below(backend, index, settled, spec, ranked, seen)
        most = words.total - len(words.hits)
        offset = max(0, start - len(ranked))
        numbers = {offset // size + 1}
        if missing := size - len(hits):
            numbers.add((offset + missing - 1) // size + 1)
        pages = yield from lockstep(
            backend._search_steps(index, replace(rest, page=n)) for n in numbers
        )
        found: dict[int, Results[I]] = dict(zip(numbers, pages, strict=True))
        below = next(iter(found.values()))
        if below.total > most and spec.collapse is None:
            # Nothing is left with the words of those above, and the engine
            # went on to look for fewer words.
            missing = 0
        else:
            total += below.total
        exact = exact and below.total_is_exact
        for place in range(offset, offset + missing):
            page, skip = divmod(place, size)
            taken = found[page + 1].hits
            if skip >= len(taken):
                break
            rank = WINDOW + place + 1
            score = (1 - hybrid[0].semantic_ratio) / (fusion.K + rank)
            hits.append(replace(taken[skip], score=score, sort_key=None))
    raw: Any = {"text": words.raw, "vector": near.raw}
    return Results(
        index=words.index,
        spec=spec,
        hits=tuple(hits),
        total=total,
        total_is_exact=exact,
        facets=words.facets,
        raw=raw,
    )


def collect[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    page: "SearchSpec",
    first: Results[I],
    k: int,
    limit: int,
) -> Steps[Results[I]]:
    """``first``, the first page of the ``k`` nearest, with the hits of the
    pages after it."""
    hits: list[Hit[I]] = []
    seen: set[str] = set()
    found = first
    while True:
        hits.extend(found.hits)
        seen.update(hit.id for hit in found)
        if (
            not found.total_is_exact
            or found.total != first.total
            or len(seen) != len(hits)
        ):
            break
        if len(hits) >= min(k, first.total) or len(found.hits) < page.page_size:
            # Some engines count all eligible vectors but return only the
            # nearest neighbours, which can be fewer than k.
            return replace(first, hits=tuple(hits[:k]))
        if len(hits) >= limit:
            break
        if len(hits) + page.page_size > limit:
            page = replace(page, page_size=math.gcd(len(hits), limit - len(hits)))
        page = replace(page, page=len(hits) // page.page_size + 1)
        found = yield from backend._search_steps(index, page)
    raise UnsupportedFeature(
        "vector results that change while they are read, or more neighbours than "
        f"the {limit} hits the engine returns",
        backend=backend.alias,
        hint="Ask for fewer neighbours (k), or search again.",
    )
