"""Combine searches on engines that take only one query string.

A single request can miss a hit that matched just the first and last
words. Search each word separately so the engine still handles typos,
single-word synonyms and prefixes. Repeated occurrences in a hit count only once.

Keyword fields need the whole search text, not its words. They contribute
their own filtered hits to the same ranking, and so do fields with an
analyzer, whose tokens are filtered on (``python_sift.backends.hosted.analysis``).

Queries combined with ``&``, ``|`` and ``~`` are searched one by one as well
(``python_sift.query.composed``) and their matches intersected, added up or
left out. What ``~`` leaves out is looked up among the hits of the queries
beside it, so only a query that is nothing but ``~`` reads every document.

A count or a ranking over part of the matches would be wrong without
saying so, so every match of each search is fetched, in batches. When one
has more than ``MAX_HITS`` or the engine's own cap, or a total the engine
only estimates, its hits are looked up among those of the other words. Where
a result could have only such words, ``UnsupportedFeature`` is raised.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import batched, groupby
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.facet_values import count_values
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, run
from python_sift.backends.hosted import analysis
from python_sift.exceptions import BackendError, UnsupportedFeature
from python_sift.query import composed, fusion, relax
from python_sift.query.evaluate import comparable, haversine_km
from python_sift.query.facets import (
    FACET_SCAN,
    Facet,
    HistogramFacet,
    TermsFacet,
    selection_filters,
    uncounted,
)
from python_sift.query.nodes import (
    And,
    Compare,
    Comparison,
    DocumentIds,
    Everything,
    Fuzzy,
    Hybrid,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Pinned,
    StartsWith,
    TextNode,
    ValueMatch,
)
from python_sift.query.sorting import SCORE, Sort, merge_order
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_HITS = 10_000
"""Matches fetched at most for one word, code or analyzed field."""
BATCH = 1000
"""Hits asked for at a time, where the engine allows pages that large."""
MAX_IDS = 1000
"""Document ids sent in one filter at most."""
_ORDERED_ALIKE = frozenset(
    {"integer", "float", "decimal", "boolean", "date", "datetime"}
)
"""Field types Python sorts as the engines do. Text depends on their collation."""


def needed(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    query = spec.query
    if query is None:
        return False
    if isinstance(query, Pinned):
        query = query.query
    if isinstance(query, Hybrid):
        query = query.text
    parts = query.children if isinstance(query, Or) else (query,)
    return any(_combines(backend, part) for part in parts) or composed.needed(
        backend, query
    )


def _combines(backend: "BaseBackend", node: Node) -> bool:
    if isinstance(node, analysis.Analyzed):
        return True
    if isinstance(node, ValueMatch):
        return backend.features.support(Feature.TEXT_KEYWORD_VALUES) is Support.EMULATED
    return (
        isinstance(node, Match)
        and node.at_least is not None
        and backend.features.support(Feature.TEXT_MINIMUM_MATCH) is Support.EMULATED
    )


def _reach(backend: "BaseBackend") -> int:
    return min(MAX_HITS, backend.features.limits.max_total_hits or MAX_HITS)


def _ids_at_once(backend: "BaseBackend") -> int:
    # A total that reaches the engine's cap may be a larger one, cut off.
    return max(1, min(MAX_IDS, _reach(backend) - 1))


class _TooMany(UnsupportedFeature):
    """More matches than can be fetched, unless other hits narrow them."""


def _refuse(backend: "BaseBackend") -> _TooMany:
    limit = _reach(backend)
    hint = (
        "This engine can't combine words, codes, analyzed fields and queries "
        "in one search, so sift needs every match of each. Narrow the search "
        "with filters or more specific text."
    )
    if limit < MAX_HITS:
        hint += f" The backend's max_total_hits ({limit}) also limits this."
    return _TooMany(
        f"combining searches over {limit} matches or with an inexact total",
        backend=backend.alias,
        hint=hint,
    )


def _changing(backend: "BaseBackend") -> UnsupportedFeature:
    return UnsupportedFeature(
        "combining searches while the matches change",
        backend=backend.alias,
        hint="The index was written to between two requests for the matches. "
        "Search again, or narrow the search.",
    )


@dataclass(frozen=True)
class _Found[I: "Index", W: Collection[Any]]:
    result: Results[I]
    words: W
    """The typed words its hits have."""
    ranked: bool = True
    """Whether the hits' positions rank them among all of the word's
    matches. Looked up a few ids at a time, they only say which ids were
    asked for together."""


type _Probes[I: "Index"] = dict[tuple[Node, Any, Any, bool], Results[I]]


@dataclass(frozen=True)
class _Reader[I: "Index"]:
    """Searches the parts of one query, and keeps the hits they find."""

    backend: "BaseBackend"
    index: type[I]
    spec: "SearchSpec"
    """The search without what waits for the combined matches."""
    hits: dict[str, Hit[I]]
    probes: _Probes[I]
    """What was searched before, by query or added filter, what its hits hold
    and whether it was to leave them out."""
    combines: bool = False
    """Whether its parts are combined (``composed.combines``), so that each
    has to find exactly what it stands for."""
    leaving_out: bool = False
    """Only the ids matter: the hits don't become results."""

    def to_leave_out(self) -> "_Reader[I]":
        spec = replace(self.spec, fields=(), highlight=())
        return replace(self, spec=spec, hits={}, leaving_out=True)


def _execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    return (
        yield Call(
            lambda: backend.execute(index, spec), lambda: backend.aexecute(index, spec)
        )
    )


def _batches[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec", enough: int | None
) -> Steps[Results[I] | None]:
    """Every match, or the first batch with an inexact total when they can't
    all be fetched or are more than ``enough``; ``None`` when a write between
    two batches left a hit out or repeated one."""
    limits = backend.features.limits
    limit = _reach(backend)
    size = limits.page_size(min(limit, BATCH))
    if limits.max_total_hits is not None:
        # Spread the hits over whole batches with at most a few left over.
        size = limit // -(-limit // size)
    page = replace(spec, page=1, page_size=size)
    first: Results[I] = yield from _execute(backend, index, page)
    if not first.total_is_exact or first.total > limit:
        return replace(first, total_is_exact=False)
    if enough is not None and first.total > max(enough, len(first.hits)):
        return replace(first, total_is_exact=False)
    hits = list(first.hits)
    page = uncounted(page)
    found = first
    while len(hits) < first.total and len(found.hits) == page.page_size:
        if len(hits) + page.page_size > limit:
            # A page ending beyond the engine's cap is refused, also when
            # the last hit is within it.
            page = replace(page, page_size=math.gcd(len(hits), limit - len(hits)))
        page = replace(page, page=len(hits) // page.page_size + 1)
        found = yield from _execute(backend, index, page)
        if not found.total_is_exact:
            return replace(first, total_is_exact=False)
        if found.total != first.total:
            return None
        hits.extend(found.hits)
    if len({hit.id for hit in hits}) != len(hits):
        return None
    if len(hits) != first.total:
        return None
    return replace(first, hits=tuple(hits))


def _window[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    spec: "SearchSpec",
    enough: int | None = None,
) -> Steps[Results[I]]:
    """Every match, or part of them with ``total_is_exact=False``: also when
    there are more than ``enough``, so asking about that many is cheaper."""
    # Batches cached at different moments would disagree every time.
    for attempt in (spec, replace(spec, cache=False)):
        found = yield from _batches(backend, index, attempt, enough)
        if found is not None:
            return found
    raise _changing(backend)


def _complete[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    found = yield from _window(backend, index, spec)
    if not found.total_is_exact:
        raise _refuse(backend)
    return found


def _every[I: "Index", W: Collection[Any]](
    reader: _Reader[I],
    searches: Iterable[tuple["SearchSpec", W]],
    required: int,
    among: Collection[str] | None,
) -> Steps[list[_Found[I, W]]]:
    """What each of ``searches`` finds, both with the typed words its hits
    have: complete for every document with ``required`` of the words, or for
    those of them whose id is ``among`` the given ones."""
    backend, index = reader.backend, reader.index
    found: list[_Found[I, W]] = []
    broad: list[tuple[SearchSpec, W, Results[I]]] = []
    loose: set[Any] = set()
    for spec, words in searches:
        asked = spec.filters[-1] if spec.query is None else spec.query
        # Typesense forgives more typos while it finds few documents, so
        # fewer candidates would match other words.
        whole = backend.family == "typesense" and isinstance(asked, Fuzzy)
        # A search for what to leave out may stop early, which is no reason
        # to refuse the same query where its hits are results.
        key = (asked, spec.fields, spec.highlight, reader.leaving_out)
        result = reader.probes.get(key)
        if result is None:
            enough = (
                len(among)
                if reader.leaving_out and among is not None and not whole
                else None
            )
            result = yield from _window(backend, index, spec, enough)
            reader.probes[key] = result
        if result.total_is_exact:
            found.append(_Found(result, words))
            continue
        loose.update(words)
        if whole or not words or (among is None and len(loose) >= required):
            raise _refuse(backend)
        broad.append((spec, words, result))
    if not broad:
        return found
    # Without other candidates these words together aren't enough for a
    # result, so every result was found by another word. Only ask which of
    # those hits have them too.
    having: defaultdict[str, set[Any]] = defaultdict(set)
    for one in found:
        for hit in one.result.hits:
            having[hit.id].update(one.words)
    candidates = [
        key
        for key in (having if among is None else among)
        if len(having.get(key, set()) | loose) >= required
    ]
    for spec, words, first in broad:
        # Typesense only forgives typos when nothing has the word as typed.
        # Asking for a hit that has it keeps the other candidates to that.
        typed = tuple(hit.id for hit in first.hits[:1])
        for chunk in batched(candidates, max(1, _ids_at_once(backend) - 1)):
            ids = DocumentIds(tuple(dict.fromkeys((*typed, *chunk))))
            narrowed = replace(spec, filters=(*spec.filters, ids))
            result = yield from _complete(backend, index, narrowed)
            wanted = set(chunk)
            hits = tuple(hit for hit in result.hits if hit.id in wanted)
            found.append(_Found(replace(result, hits=hits), words, ranked=False))
    return found


def facet_values(
    backend: "BaseBackend",
    index: type["Index"],
    spec: "SearchSpec",
    field: str,
    prefix: str,
) -> list[Bucket]:
    """Count directly on the combined hits, beyond one engine id filter."""
    from python_sift.query.search import stored_names

    probe = replace(
        spec,
        collapse=None,
        fields=stored_names(index, (field,)),
        page_size=MAX_HITS,
        boosts=(),
    )
    found = run(search(backend, index, probe))
    if not found.total_is_exact or len(found) != found.total:
        raise UnsupportedFeature(
            f"searching facet values over {MAX_HITS} combined matches",
            backend=backend.alias,
            hint="Narrow the search with filters before looking up values.",
        )
    return count_values(backend, found, field, prefix)


def _queries(part: Node) -> tuple[list[Node], int]:
    if not isinstance(part, Match) or part.at_least is None:
        return [part], 1
    words = WORD.findall(part.text)
    return [
        replace(
            part,
            text=word,
            # The engine may split one word further, and needs all its parts.
            operator=Operator.AND,
            at_least=None,
            relax=False,
            prefix_last=part.prefix_last and i == len(words) - 1,
        )
        for i, word in enumerate(words)
    ], part.words_needed(len(words))


def _remember[I: "Index"](
    hits: dict[str, Hit[I]], hit: Hit[I], spec: "SearchSpec"
) -> None:
    previous = hits.setdefault(hit.id, hit)
    if previous is hit or not hit.highlights:
        return
    marked = dict(previous.highlights)
    for field, fragments in hit.highlights.items():
        combined = tuple(dict.fromkeys((*marked.get(field, ()), *fragments)))
        marked[field] = combined[: spec.snippets.count] if spec.snippets else combined
    hits[hit.id] = replace(previous, highlights=marked)


def _extended_fields(
    index: type["Index"], fields: tuple[str, ...] | None, *extra: str
) -> tuple[str, ...] | None:
    from python_sift.query.search import stored_names

    if fields is None or not extra:
        return fields
    return tuple(dict.fromkeys((*fields, *stored_names(index, extra))))


def _values[I: "Index"](
    reader: _Reader[I], part: ValueMatch, among: Collection[str] | None
) -> Steps[dict[str, float]]:
    probe = reader.spec
    scores: dict[str, float] = {}
    if not part.value.strip() or (
        reader.backend.family == "typesense" and not part.value.strip("` \t\r\n")
    ):
        return scores
    condition = (
        StartsWith(part.field, part.value)
        if part.prefix
        else Compare(part.field, Comparison.EQ, part.value)
    )
    filtered = replace(
        probe,
        query=None,
        filters=(*probe.filters, condition),
        fields=_extended_fields(reader.index, probe.fields, part.field),
        highlight=(),
    )
    found = yield from _every(reader, [(filtered, (0,))], 1, among)
    for hit in (hit for one in found for hit in one.result.hits):
        # Engine filters can ignore case or match a prefix within a value.
        # Compare the actual stored value before admitting the hit.
        value = hit.doc._data.get(part.field)
        values = value if isinstance(value, list | tuple) else (value,)
        if part.value in values:
            scores[hit.id] = part.boost
        elif part.prefix and any(
            isinstance(v, str) and v.startswith(part.value) for v in values
        ):
            scores[hit.id] = part.boost * 0.5
        else:
            continue
        reader.hits.setdefault(hit.id, hit)
    return scores


def _analyzed[I: "Index"](
    reader: _Reader[I], part: analysis.Analyzed, among: Collection[str] | None
) -> Steps[dict[str, float]]:
    index, probe = reader.index, reader.spec
    (field,) = part.fields
    analyzer = index.get_field(field.field).element.analyzer
    assert analyzer is not None
    search = analysis.FieldSearch(part, analyzer)
    fields = probe.fields
    if search.from_text:
        fields = _extended_fields(index, fields, field.field)
    matched: dict[str, dict[str, float]] = {}
    probed = search.probes()
    filtered = replace(probe, query=None, fields=fields, highlight=())
    searches = [
        (replace(filtered, filters=(*probe.filters, condition)), words)
        for condition, words in probed.items()
    ]
    try:
        found = yield from _every(reader, searches, max(1, search.needed), among)
    except BackendError as error:
        # While a new analyzer is waiting for its first rebuild the
        # live index can still search the original text.
        message = str(error)
        if analysis.attribute(field.field) not in message or not (
            "not filterable" in message or "Could not find a filter field" in message
        ):
            raise
        original: Node = replace(part.source, fields=part.fields)
        if not reader.combines:
            return (yield from _words(reader, original, among))
        live = yield reader.backend.blocking(
            lambda: composed.prepared(reader.backend, index, original)
        )
        return (yield from _matches(reader, live, among))
    for one in found:
        for hit in one.result.hits:
            if search.from_text:
                if hit.id not in matched:
                    value = hit.doc._data.get(field.field)
                    matched[hit.id] = search.found(value)
            else:
                analysis.merge(matched.setdefault(hit.id, {}), one.words)
            reader.hits.setdefault(hit.id, hit)
    # Below an equal keyword value, as other text searches are.
    return {
        key: field.boost * (share + 1 / (fusion.K + rank) - 1 / fusion.K)
        for rank, (key, words) in enumerate(matched.items(), start=1)
        if (share := search.share(words))
    }


def _words[I: "Index"](
    reader: _Reader[I], part: Node, among: Collection[str] | None
) -> Steps[dict[str, float]]:
    searches, required = _queries(part)
    matched: defaultdict[str, set[int]] = defaultdict(set)
    ranks: defaultdict[str, float] = defaultdict(float)
    attempts: list[tuple[Node, tuple[int, ...]]] = [
        (node, (i,)) for i, node in enumerate(searches)
    ]
    if isinstance(part, Match) and part.split_join and part.at_least is not None:
        words = WORD.findall(part.text)
        for i in range(min(12, len(words) - 1)):
            joined = replace(
                part,
                text=words[i] + words[i + 1],
                at_least=None,
                relax=False,
                split_join=False,
                prefix_last=part.prefix_last and i + 2 == len(words),
            )
            attempts.append((joined, (i, i + 1)))
    found = yield from _every(
        reader,
        [(replace(reader.spec, query=node), positions) for node, positions in attempts],
        required,
        among,
    )
    for one in found:
        for hit, rank in fusion.ranked(one.result.hits):
            matched[hit.id].update(one.words)
            if one.ranked:
                ranks[hit.id] += rank
            _remember(reader.hits, hit, reader.spec)
    weight = (
        max((field.boost for field in part.fields), default=1.0)
        if isinstance(part, TextNode)
        else 1.0
    )
    # One text search scores just below its weight: at equal boosts an
    # exact code beats a loose match on the words.
    return {
        key: weight * (len(covered) + ranks[key] / len(searches) - 1 / fusion.K)
        for key, covered in matched.items()
        if len(covered) >= required
    }


def _matches[I: "Index"](
    reader: _Reader[I], node: Node, among: Collection[str] | None = None
) -> Steps[dict[str, float]]:
    """The score of every document ``node`` matches, or with ``among`` of
    every one with those ids, which a node that isn't ``composed.bounded``
    needs. Lacking a word scores nothing: it makes no result better than one
    that has what was searched for. Raises ``_TooMany`` where only ``among``
    would help."""
    if isinstance(node, And):
        return (yield from _all_of(reader, node, among))
    if isinstance(node, Or):
        scores: defaultdict[str, float] = defaultdict(float)
        for child in node.children:
            part = yield from _matches(reader, child, among)
            for key, score in part.items():
                scores[key] += score
        return dict(scores)
    if isinstance(node, Not | Everything):
        assert among is not None
        out = (
            (yield from _matches(reader.to_leave_out(), node.child, among))
            if isinstance(node, Not)
            else {}
        )
        return {key: 0.0 for key in among if key not in out}
    if isinstance(node, ValueMatch):
        found = yield from _values(reader, node, among)
    elif isinstance(node, analysis.Analyzed):
        found = yield from _analyzed(reader, node, among)
    else:
        found = yield from _words(reader, node, among)
    if among is None:
        return found
    return {key: score for key, score in found.items() if key in among}


def _all_of[I: "Index"](
    reader: _Reader[I], node: And, among: Collection[str] | None
) -> Steps[dict[str, float]]:
    # What only leaves documents out goes last, when the fewest are left.
    waiting = sorted(node.children, key=lambda child: not composed.bounded(child))
    kept = None if among is None else dict.fromkeys(among, 0.0)
    if kept is None:
        refused: _TooMany | None = None
        for position, child in enumerate(waiting):
            if not composed.bounded(child):
                break
            try:
                kept = yield from _matches(reader, child)
            except _TooMany as error:
                # Another part's hits can still be few enough to ask about.
                refused = error
                continue
            del waiting[position]
            break
        if kept is None:
            assert refused is not None
            raise refused
    for child in waiting:
        if not kept:
            break
        found = yield from _matches(reader, child, kept)
        kept = {key: score + found[key] for key, score in kept.items() if key in found}
    return kept


def _everyone[I: "Index"](reader: _Reader[I]) -> Steps[Collection[str]]:
    spec = replace(reader.spec, query=None, highlight=())
    found = yield from _window(reader.backend, reader.index, spec)
    if not found.total_is_exact:
        limit = _reach(reader.backend)
        raise UnsupportedFeature(
            f"a query that only leaves out documents, from more than {limit}",
            backend=reader.backend.alias,
            hint="sift combines queries itself on this engine, and this one starts "
            "from every document. Add text that results must match, or a filter.",
        )
    reader.hits.update((hit.id, hit) for hit in found.hits)
    return dict.fromkeys(hit.id for hit in found.hits)


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    query = spec.query.query if isinstance(spec.query, Pinned) else spec.query
    if isinstance(query, And | Or | Not):
        composed.check(backend, query)
    # A search cached before a write would disagree with later ones every time.
    for attempt in (spec, replace(spec, cache=False)):
        found = yield from _relaxed(backend, index, attempt)
        if found is not None:
            return found
    raise _changing(backend)


def _relaxed[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I] | None]:
    # Dropping the last word changes the threshold, but only a new
    # prefix needs another word search. Keep the probes for this call.
    probes: _Probes[I] = {}
    query = spec.query.query if isinstance(spec.query, Pinned) else spec.query
    assert query is not None
    combines = composed.exceeds_word_limit(backend, query)
    if not combines and isinstance(query, And | Or | Not):
        combined = query
        # Rules can come from a database.
        combines = yield backend.blocking(lambda: composed.combines(index, combined))
    while True:
        found = yield from _count(backend, index, spec, probes, combines)
        if found is None or found.total or not relax.relaxing(spec):
            return found
        fewer = relax.without_last_word(spec)
        if fewer is None:
            return found
        spec = fewer


def _sort_value(hit: Hit[Any], item: Sort) -> Any:
    value = hit.doc._data.get(item.field)
    if item.origin is not None and value is not None:
        return haversine_km(*value, *item.origin)
    return comparable(value)


def _sorted[I: "Index"](
    hits: dict[str, Hit[I]], keys: list[str], sort: Sequence[Sort]
) -> list[str]:
    """Stable sort, missing values last in either direction."""
    ordered = keys
    for item in reversed(sort):
        values = {key: _sort_value(hits[key], item) for key in ordered}
        present = [key for key in ordered if values[key] is not None]
        present.sort(key=values.__getitem__, reverse=item.descending)
        ordered = [*present, *(key for key in ordered if values[key] is None)]
    return ordered


def _merged(
    backend: "BaseBackend", facet: Facet, parts: list[FacetResult]
) -> FacetResult:
    """One facet counted over parts of the results."""
    counts: Counter[Any] = Counter()
    chosen: set[Any] = set()
    labels = (
        {backend.bucket_identity(value): value for value in facet.selected}
        if isinstance(facet, TermsFacet)
        else {}
    )
    for bucket in (bucket for part in parts for bucket in part.buckets):
        value = bucket.value
        if isinstance(facet, TermsFacet):
            value = labels.setdefault(backend.bucket_identity(value), value)
        counts[value] += bucket.count
        if bucket.selected:
            chosen.add(value)
    values = list(counts)
    if isinstance(facet, TermsFacet):
        values.sort(key=lambda value: (-counts[value], str(value)))
        values = list(dict.fromkeys((*values[: facet.size], *facet.selected)))
        chosen.update(facet.selected)
    elif isinstance(facet, HistogramFacet):
        values.sort()
    bounds = [part.stats for part in parts if part.stats is not None]
    lows = [stats.min for stats in bounds if stats.min is not None]
    highs = [stats.max for stats in bounds if stats.max is not None]
    return FacetResult(
        facet.field,
        tuple(Bucket(value, counts[value], value in chosen) for value in values),
        Stats(min(lows, default=None), max(highs, default=None)) if bounds else None,
    )


def _recount[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    spec: "SearchSpec",
    chunk: tuple[str, ...],
    facet: TermsFacet,
    selected: Results[I],
) -> Steps[FacetResult | None]:
    """All values in one batch, including values too rare for the engine's list."""
    from python_sift.query.search import stored_names

    omit = facet.field if facet.multi else None
    filters = selection_filters(spec.facets, leaving_out=omit)
    probe = replace(
        spec,
        filters=(*spec.filters, DocumentIds(chunk), *filters),
        facets=(),
        fields=stored_names(index, (facet.field,)),
    )
    found = yield from _complete(backend, index, probe)
    found_ids = {h.id for h in found}
    if not found_ids.issubset(chunk) or (not filters and found.total != len(chunk)):
        return None
    if facet.multi and facet.selected:
        if not {h.id for h in selected}.issubset(found_ids):
            return None
    elif found.total != selected.total or (
        filters and found_ids != {h.id for h in selected}
    ):
        return None
    return FacetResult(
        facet.field, tuple(count_values(backend, found, facet.field, ""))
    )


def _narrowed[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec", keys: list[str]
) -> Steps[tuple[Results[I], list[Hit[I]] | None] | None]:
    """The results among ``keys``, facets counted, and the hits left by the
    facets' selections in ``spec``'s order, or ``None`` for those when
    that's all of them. ``None`` altogether when a write since ``keys`` were
    found would leave the counts short of them.

    The engine applies the selections, counts and sorts, over a limited
    number of ids at a time.
    """
    chunks = list(batched(keys, _ids_at_once(backend))) or [()]
    facets = spec.facets
    most = min(FACET_SCAN, backend.max_values_per_facet or FACET_SCAN)
    if len(chunks) > 1:
        # A value rare in one chunk can be common in all of them together.
        spec = replace(
            spec,
            facets=tuple(
                replace(facet, size=most) if isinstance(facet, TermsFacet) else facet
                for facet in facets
            ),
        )
    selecting = bool(spec.sort or selection_filters(facets))
    parts: list[Results[I]] = []
    for chunk in chunks:
        part = replace(spec, filters=(*spec.filters, DocumentIds(chunk)))
        if selecting:
            parts.append((yield from _complete(backend, index, part)))
        else:
            part = replace(part, page=1, page_size=1, fields=())
            counted = yield from _execute(backend, index, part)
            if not counted.total_is_exact:
                raise _refuse(backend)
            if counted.total != len(chunk):
                return None
            parts.append(counted)
    first = parts[0]
    if len(chunks) > 1:
        merged = {}
        for facet in facets:
            results = []
            for chunk, part in zip(chunks, parts, strict=True):
                result = part.facets[facet.field]
                # Meilisearch's live cap can be lower than the configured one
                # until setup runs. A short list there is no proof of completeness.
                if isinstance(facet, TermsFacet) and (
                    backend.family == "meilisearch" or len(result.buckets) >= most
                ):
                    exact = yield from _recount(
                        backend, index, spec, chunk, facet, part
                    )
                    if exact is None:
                        return None
                    result = exact
                results.append(result)
            merged[facet.field] = _merged(backend, facet, results)
        first = replace(first, facets=FacetResults(merged))
    return first, [hit for part in parts for hit in part.hits] if selecting else None


def _count[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    spec: "SearchSpec",
    probes: _Probes[I],
    combines: bool,
) -> Steps[Results[I] | None]:
    """The results, or ``None`` when they changed before they were counted."""
    query = spec.query
    assert query is not None
    pins = ()
    if isinstance(query, Pinned):
        pins, query = query.ids, query.query
    stored = spec.fields
    fields = tuple(item for item in spec.sort if item.field != SCORE)
    if stored is not None:
        extra = [item.field for item in fields]
        # Like nested leaves, min/max sort keys are rebuilt from the elements.
        for item in fields:
            leaf = index.get_field(item.field).summary_of
            if leaf is not None:
                extra.append(leaf.name)
        if spec.collapse:
            extra.append(spec.collapse)
        stored = _extended_fields(index, stored, *extra)
    probe = replace(spec, facets=(), sort=(), collapse=None, boosts=(), fields=stored)
    hits: dict[str, Hit[I]] = {}
    reader = _Reader(backend, index, probe, hits, probes, combines)
    if combines:
        combined = query
        query = yield backend.blocking(
            lambda: composed.prepared(backend, index, combined)
        )
    among = None if composed.bounded(query) else (yield from _everyone(reader))
    matches = yield from _matches(reader, query, among)
    if not composed.scored(query):
        # Every result is as relevant, as in a search without text.
        matches = dict.fromkeys(matches, 1.0)
    # Pins that don't match have no score of their own.
    scores = defaultdict(float, matches)

    missing = [key for key in dict.fromkeys(pins) if key not in hits]
    for chunk in batched(missing, _ids_at_once(backend)):
        lookup = replace(
            probe,
            query=None,
            filters=(*probe.filters, DocumentIds(chunk)),
            highlight=(),
        )
        found = yield from _complete(backend, index, lookup)
        hits.update((hit.id, hit) for hit in found.hits)
    shown = (key for key in pins if key in hits)
    ordered = list(
        dict.fromkeys((*shown, *sorted(scores, key=scores.__getitem__, reverse=True)))
    )
    result = Results(index=index, spec=spec, hits=(), total=len(ordered))
    local = ()
    if backend.family == "meilisearch" and any(item.origin for item in fields):
        # Meilisearch groups points within a metre of each group's first
        # point. Removing a third point can reverse the order of two others.
        end = max(i for i, item in enumerate(fields) if item.origin) + 1
        local, fields = fields[:end], fields[end:]
        if any(
            item.origin is None
            and index.get_field(item.field).type_name not in _ORDERED_ALIKE
            for item in local
        ):
            raise UnsupportedFeature(
                "sorting combined matches by text before distance",
                backend=backend.alias,
                hint="Order by distance first, then text.",
            )
    in_engine = len(ordered) <= _ids_at_once(backend)
    if spec.facets or (fields and in_engine):
        # Let the engine apply selections, count facets and compare sort
        # values only after the minimum has been met.
        selected = replace(
            probe,
            query=None,
            facets=spec.facets,
            sort=fields if in_engine else (),
            highlight=(),
        )
        narrowed = yield from _narrowed(backend, index, selected, ordered)
        if narrowed is None:
            return None
        result, left = narrowed
        if left is not None:
            present = {hit.id for hit in left}
            ordered = (
                [hit.id for hit in left]
                if fields and in_engine
                else [key for key in ordered if key in present]
            )
    if fields and not in_engine:
        if all(
            item.origin is None
            and index.get_field(item.field).type_name in _ORDERED_ALIKE
            for item in fields
        ):
            ordered = _sorted(hits, sorted(ordered), fields)
        elif len(ordered) > 1:
            size = _ids_at_once(backend)
            if size < 2:
                raise UnsupportedFeature(
                    "comparing two matches within the engine's result window",
                    backend=backend.alias,
                )

            def order(batch: tuple[str, ...]) -> Steps[list[str]]:
                request = replace(
                    probe,
                    query=None,
                    filters=(*probe.filters, DocumentIds(batch)),
                    fields=(),
                    sort=fields,
                    highlight=(),
                )
                found = yield from _complete(backend, index, request)
                return [hit.id for hit in found]

            merged = yield from merge_order(ordered, size, order)
            if merged is None:
                return None
            ordered = merged
    if local:
        ordered = _sorted(hits, ordered if fields else sorted(ordered), local)
    for position, item in enumerate(spec.sort):
        if item.field == SCORE:
            # Keep the engine's order outside ties, and as the tie-break
            # within equal scores.
            prior = spec.sort[:position]
            ordered = [
                key
                for _, group in groupby(
                    ordered,
                    lambda k: tuple(_sort_value(hits[k], s) for s in prior),
                )
                for key in sorted(
                    group, key=scores.__getitem__, reverse=item.descending
                )
            ]
            break
    if pins:
        pinned = {key: i for i, key in enumerate(pins)}
        ordered.sort(key=lambda key: pinned.get(key, len(pins)))
    if spec.collapse:
        # The engine's id-only search doesn't know the combined ranking.
        groups = {}
        for key in ordered:
            value = backend.bucket_identity(hits[key].doc._data.get(spec.collapse))
            groups.setdefault((value, key if value is None else None), key)
        ordered = list(groups.values())
    start = (spec.page - 1) * spec.page_size
    page = tuple(
        replace(hits[key], score=None if key in pins else scores[key])
        for key in ordered[start : start + spec.page_size]
    )
    return replace(result, spec=spec, hits=page, total=len(ordered))
