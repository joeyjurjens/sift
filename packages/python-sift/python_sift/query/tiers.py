"""One result list from a few searches that never find the same document.

Meilisearch and Typesense take one query string per search, which they read
as words. A product code matched by its whole value, a field with an analyzer
of its own (found by its stored tokens) and, on Meilisearch, pinned documents
are filters there instead. Each gets a search of its own, a tier, and every
tier leaves out what the tiers above it find:

1. the pinned documents, in their order;
2. a keyword field that equals the typed text;
3. every typed word in the fields with an analyzer;
4. a keyword field that starts with the typed text, where asked for;
5. the engine's own text search of the other fields;

When none of these finds anything and not every word is required, a last try
takes any of the words in the fields with an analyzer. The engines read their
own fields the same way: words are only dropped when all of them find nothing.

No document is in two tiers, so totals and facet counts add up exactly and a
page is cut from the tiers in order. That takes as many requests with ten
matches as with ten million. Boosts order the documents within a tier, except
the pinned ones; they never move one to another tier.

An order by a field is merged from the tops of the tiers, and so goes as deep
as the page does. Collapsing needs one ranking of everything the engine
groups: there keyword and analyzed fields are read as words, like the rest.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from heapq import merge
from itertools import batched
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Steps, lockstep, run
from python_sift.backends.hosted import analysis
from python_sift.exceptions import BackendError, UnsupportedFeature
from python_sift.query import fusion, hybrid, relax
from python_sift.query.evaluate import comparable, haversine_km
from python_sift.query.facets import (
    FACET_SCAN,
    ConditionsFacet,
    TermsFacet,
    selection_filters,
)
from python_sift.query.merging import merged
from python_sift.query.nodes import (
    Compare,
    Comparison,
    DocumentIds,
    FieldBoost,
    Hybrid,
    Match,
    Nearest,
    NearestText,
    Node,
    Not,
    Operator,
    Or,
    Pinned,
    StartsWith,
    TextNode,
    ValueMatch,
)
from python_sift.query.sorting import SCORE, Sort
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def _parts(query: Node | None) -> tuple[Node, ...]:
    if isinstance(query, Pinned):
        query = query.query
    if query is None:
        return ()
    return query.children if isinstance(query, Or) else (query,)


def _filtered(backend: "BaseBackend", part: Node) -> bool:
    """Whether the engine finds ``part`` with a filter, not its text search."""
    return isinstance(part, analysis.Analyzed) or (
        isinstance(part, ValueMatch)
        and backend.features.support(Feature.TEXT_KEYWORD_VALUES) is Support.EMULATED
    )


def needed(backend: "BaseBackend", spec: "SearchSpec") -> bool:
    query = spec.query
    if isinstance(query, Pinned) and isinstance(query.query, Hybrid):
        query = query.query
    if isinstance(query, Hybrid):
        query = query.text
    if any(_filtered(backend, part) for part in _parts(query)):
        return True
    if not isinstance(query, Pinned) or isinstance(query.query, Nearest | NearestText):
        return False
    if spec.collapse is not None:
        # Neither counts the groups of pins right.
        return backend.family in {"meilisearch", "typesense"}
    # Meilisearch gets pins from a search of their own, which leaves its
    # facets without them.
    return (
        backend.family == "meilisearch"
        and bool(spec.facets)
        and isinstance(query.query, TextNode | Or)
    )


@dataclass(frozen=True)
class _Tier:
    spec: "SearchSpec"
    pins: tuple[str, ...] = ()


def _any(nodes: Iterable[Node]) -> Node | None:
    ways = tuple(dict.fromkeys(nodes))
    if not ways:
        return None
    return ways[0] if len(ways) == 1 else Or(ways)


def _conditions(
    backend: "BaseBackend", index: type["Index"], parts: Sequence[Node], loose: bool
) -> list[Node]:
    """The filter of each tier above the text search."""
    equal: list[Node] = []
    started: list[Node] = []
    every: list[Node] = []
    begun: list[Node] = []
    some: list[Node] = []
    for part in parts:
        if isinstance(part, ValueMatch):
            same = Compare(part.field, Comparison.EQ, part.value)
            # What the engine can't filter by isn't among its values either.
            if part.value.strip() and backend.can_filter(index, same):
                equal.append(same)
                if part.prefix:
                    started.append(StartsWith(part.field, part.value))
        elif isinstance(part, analysis.Analyzed):
            (field,) = part.fields
            analyzer = index.get_field(field.field).element.analyzer
            assert analyzer is not None
            found = analysis.FieldSearch(part, analyzer, backend.alias)
            every += found.whole
            begun += found.begun
            if loose:
                some += found.some
    ways = (equal, every, [*started, *begun], some)
    return [node for nodes in ways if (node := _any(nodes)) is not None]


def _can_loosen(spec: "SearchSpec") -> bool:
    return any(
        isinstance(part, analysis.Analyzed)
        and isinstance(part.source, Match)
        and not part.source.strict
        for part in _parts(spec.query)
    )


def _as_words(backend: "BaseBackend", spec: "SearchSpec") -> "SearchSpec":
    """``spec`` with the filtered parts left to the engine's text search."""
    parts = _parts(spec.query)
    if not any(_filtered(backend, part) for part in parts):
        return spec
    text = [part for part in parts if not _filtered(backend, part)]
    named = {boost.field for part in text for boost in getattr(part, "fields", ())}
    more: dict[str, FieldBoost] = {}
    first = next((part for part in text if isinstance(part, TextNode)), None)
    typed = ""
    for part in parts:
        if isinstance(part, analysis.Analyzed):
            first = first or part.source
            found = part.fields[0]
        elif isinstance(part, ValueMatch):
            typed = part.text or part.value
            found = FieldBoost(part.field, part.boost)
        else:
            continue
        if found.field not in named:
            more.setdefault(found.field, found)
    if more:
        base = first if first is not None else Match(typed, operator=Operator.AND)
        own = base.fields if first in text else ()
        whole = replace(base, fields=(*own, *more.values()))
        text = [whole, *(part for part in text if part is not first)]
    query: Node = text[0] if len(text) == 1 else Or(tuple(text))
    if isinstance(spec.query, Pinned):
        query = Pinned(spec.query.ids, query)
    return replace(spec, query=query)


def _tiers(
    backend: "BaseBackend",
    index: type["Index"],
    spec: "SearchSpec",
    loose: bool = False,
) -> list[_Tier]:
    query = spec.query
    pins = query.ids if isinstance(query, Pinned) else ()
    parts = _parts(query)
    filtered = [part for part in parts if _filtered(backend, part)]
    # Words are dropped when no tier finds anything, not when one doesn't.
    text = tuple(
        replace(part, relax=False) if filtered and isinstance(part, Match) else part
        for part in parts
        if not _filtered(backend, part)
    )
    tiers: list[_Tier] = []
    above: list[Node] = []

    def add(search: "SearchSpec", *own: Node, pins: tuple[str, ...] = ()) -> None:
        kept = (*own, *(Not(node) for node in above))
        hooks = search.native
        if hooks:
            hooks = (*hooks, backend.keeping(index, kept))
        filters = (*search.filters, *kept)
        tiers.append(_Tier(replace(search, filters=filters, native=hooks), pins))
        above.extend(own)

    plain = replace(
        spec,
        query=None,
        highlight=(),
        snippets=None,
        # Every match of a filter is as relevant, until boosts tell them apart.
        sort=tuple(i for i in spec.sort if i.field != SCORE or spec.boosts),
    )
    pins = tuple(key for key in pins if backend.can_filter(index, DocumentIds((key,))))
    for some in batched(pins, backend.features.limits.page_size(max(1, len(pins)))):
        add(replace(plain, sort=(), boosts=()), DocumentIds(some), pins=some)
    if plain.boosts and not backend.can_boost(index, plain):
        # Without words, some engines can't order by both boosts and fields.
        fields = tuple(item for item in plain.sort if item.field != SCORE)
        plain = replace(plain, boosts=(), sort=fields)
    for node in _conditions(backend, index, filtered, loose):
        add(plain, node)
    if text:
        add(replace(spec, query=text[0] if len(text) == 1 else Or(text)))
    return tiers


class _Pages[I: "Index"]:
    """The pages read of each tier, so that none is asked for twice."""

    def __init__(
        self, backend: "BaseBackend", index: type[I], tiers: list[_Tier]
    ) -> None:
        self.backend = backend
        self.index = index
        self.tiers = tiers
        self.pages: dict[tuple[int, int, int], Results[I]] = {}

    def read(self, wanted: Iterable[tuple[int, int, int]]) -> Steps[None]:
        """Fetch pages, each a tier, a page number and a page size."""
        missing = [key for key in dict.fromkeys(wanted) if key not in self.pages]
        if not missing:
            return
        first = not self.pages
        searches = [
            replace(
                self.tiers[tier].spec,
                page=page,
                page_size=size,
                facets=self.tiers[tier].spec.facets if first else (),
                filters=self.tiers[tier].spec.filters
                if first
                else (
                    *self.tiers[tier].spec.filters,
                    *selection_filters(self.tiers[tier].spec.facets),
                ),
            )
            for tier, page, size in missing
        ]

        found = yield from lockstep(
            self.backend._search_steps(self.index, spec) for spec in searches
        )
        self.pages.update(zip(missing, found, strict=True))

    def slice(self, tier: int, start: int, stop: int, size: int) -> list[Hit[I]]:
        hits: list[Hit[I]] = []
        while start < stop:
            page, skip = divmod(start, size)
            taken = self.pages[tier, page + 1, size].hits[skip : skip + stop - start]
            if not taken:
                break
            hits.extend(taken)
            start += len(taken)
        return hits


def _covering(
    tier: int, start: int, stop: int, size: int
) -> list[tuple[int, int, int]]:
    if start >= stop:
        return []
    return [
        (tier, page + 1, size) for page in range(start // size, (stop - 1) // size + 1)
    ]


def _sort_value(hit: Hit[Any], item: Sort) -> Any:
    value = hit.doc._data.get(item.field)
    if value is None:
        return None
    if item.origin is not None:
        return haversine_km(*value, *item.origin)
    value = comparable(value)
    return value.casefold() if isinstance(value, str) else value


class _Descending:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Descending) and self.value == other.value

    def __lt__(self, other: "_Descending") -> bool:
        return other.value < self.value


def _place(hit: Hit[Any], sort: Sequence[Sort]) -> tuple[Any, ...]:
    """Where ``sort`` puts a hit; missing values last in either direction."""
    place: list[Any] = []
    for item in sort:
        value = _sort_value(hit, item)
        place.append(value is None)
        if value is not None:
            place.append(_Descending(value) if item.descending else value)
    return tuple(place)


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    found, _, _ = yield from _settled(backend, index, spec)
    return found


def _settled[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[tuple[Results[I], "SearchSpec", bool]]:
    """The results, the search they are of and whether any word was enough:
    each try asks for less, as long as nothing but pins is found."""
    loose = False
    while True:
        try:
            found, organic = yield from _ranked(backend, index, spec, loose)
        except BackendError as error:
            # While a new analyzer waits for its first rebuild, the live
            # index can only search the original text.
            message = str(error)
            if analysis.PREFIX not in message or not (
                "not filterable" in message
                or "Could not find a filter field" in message
            ):
                raise
            spec = _untokenized(spec)
            if needed(backend, spec):
                continue
            return (yield from _execute(backend, index, spec)), spec, False
        if organic or spec.collapse is not None:
            return found, spec, loose
        if not loose and _can_loosen(spec):
            loose = True
            continue
        fewer = relax.without_last_word(spec) if relax.relaxing(spec) else None
        if fewer is None:
            return found, spec, loose
        spec, loose = fewer, False


def _untokenized(spec: "SearchSpec") -> "SearchSpec":
    def original(part: Node) -> Node:
        if isinstance(part, analysis.Analyzed):
            return replace(part.source, fields=part.fields)
        return part

    query = spec.query
    parts = tuple(original(part) for part in _parts(query))
    whole = parts[0] if len(parts) == 1 else Or(parts)
    if isinstance(query, Pinned):
        whole = Pinned(query.ids, whole)
    return replace(spec, query=whole)


def _execute[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    return (yield from backend._search_steps(index, spec))


def _ranked[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec", loose: bool = False
) -> Steps[tuple[Results[I], int]]:
    """The results, and how many of them aren't pins."""
    if spec.collapse is not None:
        spec = _as_words(backend, spec)
        if needed(backend, spec):
            found = yield from _grouped(backend, index, spec)
        else:
            found = yield from _execute(backend, index, spec)
        return found, found.total
    sort = _fields_sorted(spec)
    if sort and spec.fields is not None:
        spec = replace(
            spec, fields=_extended(index, spec.fields, [item.field for item in sort])
        )
    asked = spec
    spec = replace(spec, facets=_whole_lists(backend, spec))
    tiers = _tiers(backend, index, spec, loose)
    if not tiers:
        nothing = replace(spec, query=None, filters=(*spec.filters, DocumentIds(())))
        found = yield from _execute(backend, index, nothing)
        return replace(found, spec=asked), 0
    pages = _Pages(backend, index, tiers)
    size, start = spec.page_size, (spec.page - 1) * spec.page_size
    stop = start + size
    lead = [n for n, tier in enumerate(tiers) if tier.pins]
    # Most pages come from the last tier, with little or nothing above it.
    sizes = {n: max(size, len(tiers[n].pins)) for n in range(len(tiers))}
    first = {
        n: (
            n,
            spec.page if n == len(tiers) - 1 and n not in lead and not sort else 1,
            sizes[n],
        )
        for n in range(len(tiers))
    }
    yield from pages.read(first.values())
    counted = [pages.pages[first[n]] for n in range(len(tiers))]
    for n in lead:
        _require_pins(backend, tiers[n], counted[n])
    totals = [found.total for found in counted]
    hits: list[Hit[I]] = []
    if sort:
        hits = yield from _merged_order(pages, totals, lead, sort, start, stop, size)
    else:
        cuts = []
        passed = 0
        for n, total in enumerate(totals):
            cut = (max(0, start - passed), min(total, stop - passed))
            cuts.append((n, *cut))
            passed += total
        yield from pages.read(
            key
            for n, begin, end in cuts
            if n not in lead
            for key in _covering(n, begin, end, sizes[n])
        )
        for n, begin, end in cuts:
            if begin >= end:
                continue
            if n in lead:
                hits += _pinned(tiers[n], counted[n])[begin:end]
            else:
                hits += pages.slice(n, begin, end, sizes[n])
    total = sum(totals)
    facets = yield from _added_up(backend, index, asked, tiers, counted)
    pinned = {key for n in lead for key in tiers[n].pins}
    found = replace(
        counted[-1],
        spec=asked,
        hits=tuple(
            replace(
                hit,
                score=None if hit.id in pinned else 1 / (fusion.K + start + place),
            )
            for place, hit in enumerate(hits, start=1)
        ),
        total=total,
        total_is_exact=all(found.total_is_exact for found in counted),
        facets=FacetResults(facets),
        raw=[found.raw for found in counted],
        from_cache=all(found.from_cache for found in counted),
    )
    return found, total - sum(totals[n] for n in lead)


def _added_up(
    backend: "BaseBackend",
    index: type["Index"],
    spec: "SearchSpec",
    tiers: list[_Tier],
    counted: Sequence[Results[Any]],
) -> Steps[dict[str, FacetResult]]:
    """The facets of all tiers together. A value shown that a tier's list of
    the most frequent ones left out is counted there by itself."""
    facets: dict[str, FacetResult] = {}
    asked: list[tuple[str, tuple[Any, ...]]] = []
    searches: list[SearchSpec] = []
    identity = backend.bucket_identity
    for facet in spec.facets:
        lists = [found.facets[facet.field] for found in counted]
        facets[facet.field] = whole = merged(backend, facet, lists)
        if not isinstance(facet, TermsFacet) or len(tiers) < 2:
            continue
        for tier, listed in zip(tiers, lists, strict=True):
            if len(listed.buckets) < _listed(backend, facet):
                continue
            known = {identity(bucket.value) for bucket in listed.buckets}
            values = [b.value for b in whole.buckets if identity(b.value) not in known]
            own = facet.field if facet.multi else None
            search = _counting(
                replace(
                    tier.spec,
                    filters=(
                        *tier.spec.filters,
                        *selection_filters(spec.facets, leaving_out=own),
                    ),
                ),
                backend,
                index,
                facet.field,
                values,
            )
            if search is not None:
                asked.append((facet.field, tuple(values)))
                searches.append(search)
    found = yield from lockstep(backend._search_steps(index, one) for one in searches)
    for (field, values), results in zip(asked, found, strict=True):
        missed = {
            identity(value): bucket.count
            for value, bucket in zip(values, results.facets[field].buckets, strict=True)
        }
        whole = facets[field]
        buckets = [
            replace(b, count=b.count + missed.get(identity(b.value), 0))
            for b in whole.buckets
        ]
        facets[field] = replace(whole, buckets=tuple(buckets))
    return facets


def _counting(
    spec: "SearchSpec",
    backend: "BaseBackend",
    index: type["Index"],
    field: str,
    values: Sequence[Any],
) -> "SearchSpec | None":
    """A search counting how many matches have each of ``values``."""
    conditions = tuple(Compare(field, Comparison.EQ, value) for value in values)
    if not conditions or not all(backend.can_filter(index, c) for c in conditions):
        return None
    counts = (ConditionsFacet(field, conditions),)
    return replace(spec, facets=counts, fields=(), boosts=(), page=1, page_size=1)


def _fields_sorted(spec: "SearchSpec") -> tuple[Sort, ...]:
    """What orders the results before relevance does."""
    fields: list[Sort] = []
    for item in spec.sort:
        if item.field == SCORE:
            break
        fields.append(item)
    return tuple(fields)


def _merged_order[I: "Index"](
    pages: _Pages[I],
    totals: list[int],
    lead: list[int],
    sort: tuple[Sort, ...],
    start: int,
    stop: int,
    size: int,
) -> Steps[list[Hit[I]]]:
    pinned = [
        hit
        for n in lead
        for hit in _pinned(
            pages.tiers[n], pages.pages[n, 1, max(size, len(pages.tiers[n].pins))]
        )
    ]
    start, stop = start - len(pinned), stop - len(pinned)
    depth = max(0, stop)
    batch = pages.backend.features.limits.page_size(max(size, min(depth, 1000)))
    if batch < size or depth <= size:
        batch = size
    others = [n for n in range(len(pages.tiers)) if n not in lead]
    yield from pages.read(
        key for n in others for key in _covering(n, 0, min(totals[n], depth), batch)
    )
    ranked = merge(
        *(
            [
                (_place(hit, sort), n, place, hit)
                for place, hit in enumerate(
                    pages.slice(n, 0, min(totals[n], depth), batch)
                )
            ]
            for n in others
        ),
        key=lambda item: item[:3],
    )
    ordered = [item[3] for item in ranked]
    return [
        *pinned[max(0, start + len(pinned)) : max(0, stop + len(pinned))],
        *ordered[max(0, start) : depth],
    ]


def _pinned[I: "Index"](tier: _Tier, found: Results[I]) -> list[Hit[I]]:
    order = {key: place for place, key in enumerate(tier.pins)}
    return sorted(found.hits, key=lambda hit: order.get(hit.id, len(order)))


def _require_pins(backend: "BaseBackend", tier: _Tier, found: Results[Any]) -> None:
    ids = {hit.id for hit in found}
    if len(ids) == len(found) == found.total and ids.issubset(tier.pins):
        return
    raise UnsupportedFeature(
        "ordering an incomplete set of pinned documents",
        backend=backend.alias,
        hint="Pin fewer documents, or raise max_total_hits and run sift setup.",
    )


def _listed(backend: "BaseBackend", facet: TermsFacet) -> int:
    most = min(FACET_SCAN, backend.max_values_per_facet or FACET_SCAN)
    return max(facet.size, most)


def _whole_lists(backend: "BaseBackend", spec: "SearchSpec") -> tuple[Any, ...]:
    """The facets with lists long enough to add up: a value rare in one tier
    can be common in another."""
    return tuple(
        replace(facet, size=_listed(backend, facet))
        if isinstance(facet, TermsFacet)
        else facet
        for facet in spec.facets
    )


def _extended(
    index: type["Index"], fields: tuple[str, ...], extra: Iterable[str]
) -> tuple[str, ...]:
    from python_sift.query.search import stored_names

    names = []
    for name in extra:
        names.append(name)
        # Smallest and largest nested values are rebuilt from the elements.
        leaf = index.get_field(name).summary_of
        if leaf is not None:
            names.append(leaf.name)
    return tuple(dict.fromkeys((*fields, *stored_names(index, names))))


def _grouped[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps[Results[I]]:
    """Pins and then the best hit of every group none of them is in."""
    field = spec.collapse
    assert field is not None
    fields = spec.fields
    if fields is not None:
        fields = _extended(index, fields, [field])
    plain = replace(spec, facets=(), fields=fields)
    *lead_tiers, rest = _tiers(backend, index, replace(plain, collapse=None))
    lookups = [
        replace(
            tier.spec,
            filters=(*tier.spec.filters, *selection_filters(spec.facets)),
            page=1,
            page_size=len(tier.pins),
        )
        for tier in lead_tiers
    ]
    asked: list[Steps[Any]] = [backend._search_steps(index, one) for one in lookups]
    if spec.facets:
        # Facets count documents, not groups, pins included.
        every = replace(spec, collapse=None, boosts=(), page=1, page_size=1)
        asked.append(_ranked(backend, index, every))
    answers = yield from lockstep(asked)
    pinned = answers[: len(lookups)]
    leaders: dict[Any, Hit[I]] = {}
    for tier, found in zip(lead_tiers, pinned, strict=True):
        _require_pins(backend, tier, found)
    for hit in (
        hit
        for tier, found in zip(lead_tiers, pinned, strict=True)
        for hit in _pinned(tier, found)
    ):
        value = hit.doc._data.get(field)
        key = ("", hit.id) if value is None else (backend.bucket_identity(value), "")
        leaders.setdefault(key, hit)
    values = (hit.doc._data.get(field) for hit in leaders.values())
    taken = hybrid.without_groups(backend, index, field, values)
    others = replace(
        rest.spec,
        collapse=field,
        filters=(*rest.spec.filters, *selection_filters(spec.facets), *taken),
        native=(*rest.spec.native, backend.keeping(index, taken))
        if rest.spec.native
        else (),
    )
    start, size = (spec.page - 1) * spec.page_size, spec.page_size
    lead = list(leaders.values())
    begin = max(0, start - len(lead))
    end = max(0, start + size - len(lead))
    pages = _Pages(backend, index, [_Tier(others)])
    yield from pages.read(_covering(0, begin, end, size) or [(0, 1, size)])
    counted = next(iter(pages.pages.values()))
    facets = answers[-1][0].facets if spec.facets else counted.facets
    return replace(
        counted,
        spec=spec,
        hits=(
            *(replace(hit, score=None) for hit in lead[start : start + size]),
            *pages.slice(0, begin, end, size),
        ),
        total=len(lead) + counted.total,
        facets=facets,
    )


def facet_values(
    backend: "BaseBackend",
    index: type["Index"],
    spec: "SearchSpec",
    field: str,
    prefix: str,
    size: int,
) -> list[Bucket]:
    spec = replace(spec, collapse=None, page=1, page_size=1)
    loose = False
    if _can_loosen(spec) or relax.relaxing(spec):
        _, spec, loose = run(_settled(backend, index, spec))
    counts: dict[Any, int] = {}
    labels: dict[Any, Any] = {}
    identity = backend.bucket_identity
    tiers = _tiers(backend, index, spec, loose)
    listed = [
        {
            identity(bucket.value): bucket
            for bucket in backend._facet_values(
                index, tier.spec, field, prefix, max(size, FACET_SCAN)
            )
        }
        for tier in tiers
    ]
    for bucket in (bucket for buckets in listed for bucket in buckets.values()):
        key = identity(bucket.value)
        labels.setdefault(key, bucket.value)
        counts[key] = counts.get(key, 0) + bucket.count
    ordered = sorted(counts, key=lambda key: (-counts[key], str(labels[key])))[:size]
    # What one search lists, another can have among its rarer values.
    searches = []
    for tier, buckets in zip(tiers, listed, strict=True):
        missing = [key for key in ordered if key not in buckets]
        values = [labels[key] for key in missing]
        search = _counting(tier.spec, backend, index, field, values)
        if search is not None:
            searches.append((missing, search))
    found = run(lockstep(backend._search_steps(index, one) for _, one in searches))
    for (missing, _), results in zip(searches, found, strict=True):
        for key, bucket in zip(missing, results.facets[field].buckets, strict=True):
            counts[key] += bucket.count
    ordered.sort(key=lambda key: (-counts[key], str(labels[key])))
    return [Bucket(labels[key], counts[key]) for key in ordered]
