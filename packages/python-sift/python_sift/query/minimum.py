"""Combine searches on engines that take only one query string.

A single request can miss a hit that matched just the first and last
words. Search each word separately so the engine still handles typos,
single-word synonyms and prefixes. Repeated occurrences in a hit count only once.

Keyword fields need the whole search text, not its words. They contribute
their own filtered hits to the same ranking, and so do fields with an
analyzer, whose tokens are filtered on (``python_sift.backends.hosted.analysis``).
"""

from collections import defaultdict
from dataclasses import replace
from itertools import groupby
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps, run
from python_sift.backends.hosted import analysis
from python_sift.exceptions import BackendError
from python_sift.query import fusion, relax
from python_sift.query.nodes import (
    Compare,
    Comparison,
    DocumentIds,
    Hybrid,
    Match,
    Node,
    Or,
    Pinned,
    StartsWith,
    TextNode,
    ValueMatch,
)
from python_sift.query.sorting import SCORE
from python_sift.results import Hit, Results
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def needed(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    query = spec.query
    if query is None:
        return False
    if isinstance(query, Pinned):
        query = query.query
    if isinstance(query, Hybrid):
        query = query.text
    if isinstance(query, Or):
        return any(_combines(backend, part) for part in query.children)
    return _combines(backend, query)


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


def _window[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec", limit: int
) -> Steps[Results[I]]:
    size = min(limit, backend.features.limits.max_page_size or limit)
    hits: list[Hit[I]] = []
    page = replace(spec, page=1, page_size=size)
    while True:
        found: Results[I] = yield Call(
            lambda: backend.execute(index, page),
            lambda: backend.aexecute(index, page),
        )
        if page.page == 1:
            first = found
        hits.extend(found.hits)
        if len(found.hits) < size or len(hits) >= min(limit, found.total):
            return replace(
                first,
                hits=tuple(hits[:limit]),
                total_is_exact=first.total_is_exact and first.total <= limit,
            )
        page = replace(page, page=page.page + 1)


def for_facets(
    backend: "BaseBackend", index: type["Index"], spec: "SearchSpec"
) -> "SearchSpec":
    """Narrow a native facet-value search to the same qualifying documents."""
    limit = min(
        fusion.MAX_WINDOW, backend.features.limits.max_total_hits or fusion.MAX_WINDOW
    )
    probe = replace(spec, collapse=None, fields=(), boosts=())
    found = run(search(backend, index, replace(probe, page_size=limit)))
    ids = DocumentIds(tuple(hit.id for hit in found.hits))
    return replace(probe, query=None, filters=(*probe.filters, ids))


def _queries(part: Node) -> tuple[list[Node], int]:
    if not isinstance(part, Match) or part.at_least is None:
        return [part], 1
    words = WORD.findall(part.text)
    return [
        replace(
            part,
            text=word,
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


def _values[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    probe: "SearchSpec",
    part: ValueMatch,
    limit: int,
    hits: dict[str, Hit[I]],
    scores: dict[str, float],
) -> Steps[bool]:
    if not part.value.strip() or (
        backend.family == "typesense" and not part.value.strip("` \t\r\n")
    ):
        return True
    condition = (
        StartsWith(part.field, part.value)
        if part.prefix
        else Compare(part.field, Comparison.EQ, part.value)
    )
    fields = probe.fields
    if fields is not None and part.field not in fields:
        fields = (*fields, part.field)
    filtered = replace(
        probe,
        query=None,
        filters=(*probe.filters, condition),
        fields=fields,
        highlight=(),
    )
    found = yield from _window(backend, index, filtered, limit)
    candidates = {hit.id: hit for hit in found}
    if part.prefix and (not found.total_is_exact or len(found.hits) == limit):
        # A filter doesn't rank equal values ahead of longer ones. An
        # exact code may be beyond the prefix window.
        equal = Compare(part.field, Comparison.EQ, part.value)
        matches = yield from _window(
            backend, index, replace(filtered, filters=(*probe.filters, equal)), limit
        )
        candidates.update((hit.id, hit) for hit in matches)
    for hit in candidates.values():
        # Engine filters can ignore case or match a prefix within a value.
        # Compare the actual stored value before admitting the hit.
        value = hit.doc._data.get(part.field)
        values = value if isinstance(value, list | tuple) else (value,)
        if part.value in values:
            scores[hit.id] += part.boost
        elif part.prefix and any(
            isinstance(v, str) and v.startswith(part.value) for v in values
        ):
            scores[hit.id] += part.boost * 0.5
        else:
            continue
        hits.setdefault(hit.id, hit)
    return found.total_is_exact


def _analyzed[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    probe: "SearchSpec",
    part: analysis.Analyzed,
    limit: int,
    hits: dict[str, Hit[I]],
    scores: dict[str, float],
) -> Steps[bool]:
    (field,) = part.fields
    analyzer = index.get_field(field.field).element.analyzer
    assert analyzer is not None
    search = analysis.FieldSearch(part, analyzer)
    fields = probe.fields
    if search.from_text and fields is not None and field.field not in fields:
        fields = (*fields, field.field)
    matched: dict[str, dict[str, float]] = {}
    exact = True
    for condition, words in search.probes().items():
        filtered = replace(
            probe,
            query=None,
            filters=(*probe.filters, condition),
            fields=fields,
            highlight=(),
        )
        try:
            found = yield from _window(backend, index, filtered, limit)
        except BackendError as error:
            # While a new analyzer is waiting for its first rebuild the
            # live index can still search the original text.
            message = str(error)
            if analysis.attribute(field.field) not in message or not (
                "not filterable" in message
                or "Could not find a filter field" in message
            ):
                raise
            original = replace(part.source, fields=part.fields)
            live = yield from _window(
                backend, index, replace(probe, query=original), limit
            )
            for hit, rank in fusion.ranked(live.hits):
                _remember(hits, hit, probe)
                scores[hit.id] += field.boost * (1 + rank - 1 / fusion.K)
            return live.total_is_exact
        exact &= found.total_is_exact
        for hit in found.hits:
            if search.from_text:
                if hit.id not in matched:
                    value = hit.doc._data.get(field.field)
                    matched[hit.id] = search.found(value)
            else:
                analysis.merge(matched.setdefault(hit.id, {}), words)
            hits.setdefault(hit.id, hit)
    for rank, (key, words) in enumerate(matched.items(), start=1):
        if share := search.share(words):
            # Below an equal keyword value, as other text searches are.
            scores[key] += field.boost * (share + 1 / (fusion.K + rank) - 1 / fusion.K)
    return exact


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    # Dropping the last word changes the threshold, but only a new
    # prefix needs another word search. Keep the probes for this call.
    probes: dict[Match, Results[I]] = {}
    while True:
        found = yield from _count(backend, index, spec, probes)
        if found.total or not relax.relaxing(spec):
            return found
        fewer = relax.without_last_word(spec)
        if fewer is None:
            return found
        spec = fewer


def _count[I: "Index"](
    backend: "BaseBackend",
    index: type[I],
    spec: "SearchSpec",
    probes: dict[Match, Results[I]],
) -> Steps[Results[I]]:
    query = spec.query
    assert query is not None
    pins = ()
    if isinstance(query, Pinned):
        pins, query = query.ids, query.query
    limit = min(
        fusion.MAX_WINDOW, backend.features.limits.max_total_hits or fusion.MAX_WINDOW
    )
    stored = spec.fields
    fields = tuple(item for item in spec.sort if item.field != SCORE)
    if stored is not None:
        extra = [item.field for item in fields]
        if spec.collapse:
            extra.append(spec.collapse)
        stored = tuple(dict.fromkeys((*stored, *extra)))
    probe = replace(spec, facets=(), sort=(), collapse=None, boosts=(), fields=stored)
    hits: dict[str, Hit[I]] = {}
    scores: defaultdict[str, float] = defaultdict(float)
    exact = True
    # A mixed profile matches if any one of its field groups matches.
    for part in query.children if isinstance(query, Or) else (query,):
        if isinstance(part, ValueMatch):
            exact &= yield from _values(
                backend, index, probe, part, limit, hits, scores
            )
            continue
        if isinstance(part, analysis.Analyzed):
            exact &= yield from _analyzed(
                backend, index, probe, part, limit, hits, scores
            )
            continue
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
        for node, positions in attempts:
            if isinstance(node, Match) and node in probes:
                found = probes[node]
            else:
                found = yield from _window(
                    backend, index, replace(probe, query=node), limit
                )
                if isinstance(node, Match):
                    probes[node] = found
            exact &= found.total_is_exact
            for hit, rank in fusion.ranked(found.hits):
                matched[hit.id].update(positions)
                ranks[hit.id] += rank
                _remember(hits, hit, spec)
        weight = (
            max((field.boost for field in part.fields), default=1.0)
            if isinstance(part, TextNode)
            else 1.0
        )
        for key, covered in matched.items():
            count = len(covered)
            if count >= required:
                # One text search scores just below its weight: at equal
                # boosts an exact code beats a loose match on the words.
                scores[key] += weight * (
                    count + ranks[key] / len(searches) - 1 / fusion.K
                )

    ordered = list(
        dict.fromkeys((*pins, *sorted(scores, key=scores.__getitem__, reverse=True)))
    )
    exact &= len(ordered) <= limit
    ordered = ordered[:limit]
    result = Results(index=index, spec=spec, hits=(), total=len(ordered))
    if spec.facets or fields or pins:
        # Let the engine apply selections, count facets and compare sort
        # values only after the minimum has been met.
        selected = replace(
            spec,
            query=None,
            filters=(*spec.filters, DocumentIds(tuple(ordered))),
            sort=fields,
            fields=stored,
            collapse=None,
            highlight=(),
            boosts=(),
        )
        result = yield from _window(backend, index, selected, limit)
        present = {hit.id: hit for hit in result.hits}
        hits = {key: hits.get(key, hit) for key, hit in present.items()}
        ordered = (
            list(present) if fields else [key for key in ordered if key in present]
        )
        exact &= result.total_is_exact
    for position, item in enumerate(spec.sort):
        if item.field == SCORE:
            # Keep the engine's order outside ties, and as the tie-break
            # within equal scores.
            prior = spec.sort[:position]
            ordered = [
                key
                for _, group in groupby(
                    ordered,
                    lambda k: tuple(hits[k].doc._data.get(s.field) for s in prior),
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
            value = hits[key].doc._data.get(spec.collapse)
            groups.setdefault((value, key if value is None else None), key)
        ordered = list(groups.values())
    start = (spec.page - 1) * spec.page_size
    page = tuple(
        replace(hits[key], score=None if key in pins else scores[key])
        for key in ordered[start : start + spec.page_size]
    )
    return replace(
        result, spec=spec, hits=page, total=len(ordered), total_is_exact=exact
    )
