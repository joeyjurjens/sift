"""A pure-Python backend for tests and as the reference implementation.

It favours obvious semantics over speed: every search scans every document.
Scoring is a simple weighted term count, enough to make relevance ordering
testable without pretending to be BM25.
"""

import datetime as dt
import functools
import math
from collections import Counter
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import vectors
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.base.features import Feature, Features
from python_sift.backends.base.pinning import PINNED_SCORE
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.display import highlight
from python_sift.exceptions import InvalidCursor
from python_sift.query import ranking, spelling, typos
from python_sift.query.evaluate import (
    ID_KEY,
    Data,
    Predicate,
    PredicateCompiler,
    comparable,
    haversine_km,
    stored_values,
)
from python_sift.query.facets import (
    CalendarInterval,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.nodes import (
    And,
    Autocomplete,
    Everything,
    FieldBoost,
    Fuzzy,
    Match,
    Nearest,
    Node,
    Not,
    Or,
    Phrase,
    Pinned,
    Similarity,
    TextNode,
    ValueMatch,
)
from python_sift.query.sorting import SCORE, by_score
from python_sift.query.typos import AUTO, Typos
from python_sift.results import (
    Bucket,
    FacetResult,
    FacetResults,
    Highlights,
    Hit,
    Results,
    Stats,
)
from python_sift.schema.fields import VectorField
from python_sift.schema.index import Document
from python_sift.text import stemming
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type Scorer = Callable[[Data], float]
type Row = tuple[str, Data, float | None]


_PREFIX_SHARE = 0.5
"""What a word that a prefix only starts scores, against the whole word."""
_TYPO_SHARE = 0.5
"""What a word with typos counts for against one spelled right."""


def _tokens(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return [token for item in value for token in _tokens(item)]
    return WORD.findall(str(value).lower())


class Stored(dict[str, Any]):
    """Keep stems alongside, but not in, the document returned to callers."""

    def __init__(self, data: Data, stemmers: dict[str, stemming.Stem]) -> None:
        super().__init__(data)
        self.stems = {
            name: [stem(word) for word in _tokens(data.get(name))]
            for name, stem in stemmers.items()
        }


_STEMS = "\x00stems"


def _indexed(data: Data, name: str) -> list[str]:
    stems = data[_STEMS]
    return stems[name] if name in stems else _tokens(data.get(name))


GEO_KEY = "\x00geo:"
"""Sort keys for distance sorts: ``GEO_KEY`` + field, lat and lon."""


def _sort_name(sort: Any) -> str:
    if sort.origin is None:
        return sort.field
    lat, lon = sort.origin
    return f"{GEO_KEY}{sort.field}:{lat!r}:{lon!r}"


def _distance(data: Data, name: str) -> float | None:
    field, lat, lon = name[len(GEO_KEY) :].split(":")
    point = data.get(field)
    if point is None:
        return None
    return haversine_km(point.lat, point.lon, float(lat), float(lon))


def _in_range(value: Any, bounds: tuple[Any, Any]) -> bool:
    value = comparable(value)
    lower, upper = (comparable(bound) for bound in bounds)
    return (lower is None or value >= lower) and (upper is None or value < upper)


def _compare(
    a: tuple[Any, ...], b: tuple[Any, ...], keys: list[tuple[str, bool]]
) -> int:
    """Order two sort keys: each key in its direction, nulls last, then the id."""
    for (_, descending), left, right in zip(keys, a, b, strict=False):
        if left == right:
            continue
        if left is None:
            return 1
        if right is None:
            return -1
        smaller = left < right
        return (1 if smaller else -1) if descending else (-1 if smaller else 1)
    return (a[-1] > b[-1]) - (a[-1] < b[-1])


class TextCompiler(Compiler[Scorer]):
    """Compiles text nodes to scorers; a score of 0 means no match."""

    def __init__(
        self,
        default_fields: tuple[FieldBoost, ...],
        stemmers: dict[str, stemming.Stem],
        similarities: Mapping[str, Similarity] | None = None,
        typos: Typos | None = None,
    ) -> None:
        self.default_fields = default_fields
        self.stemmers = stemmers
        self.similarities = similarities or {}
        self.typos = typos
        """The index's typo rules, for searches without their own."""

    def _analyzed(
        self, node: TextNode, words: list[str]
    ) -> dict[FieldBoost, list[str]]:
        return {
            field: [stem(word) for word in words]
            if (stem := self.stemmers.get(field.field))
            else words
            for field in node.fields or self.default_fields
        }

    @handles(Nearest)
    def nearest(self, node: Nearest) -> Scorer:
        similarity = self.similarities[node.field]

        def score(data: Data) -> float:
            vector = data.get(node.field)
            return vectors.score(similarity, node.vector, vector) if vector else 0.0

        return score

    @handles(And)
    def and_(self, node: And) -> Scorer:
        parts = [self.compile(child) for child in node.children]

        def score(data: Data) -> float:
            scores = [part(data) for part in parts]
            return sum(scores) if all(scores) else 0.0

        return score

    @handles(Or)
    def or_(self, node: Or) -> Scorer:
        parts = [self.compile(child) for child in node.children]
        return lambda data: sum(part(data) for part in parts)

    @handles(Not)
    def not_(self, node: Not) -> Scorer:
        inner = self.compile(node.child)
        return lambda data: 0.0 if inner(data) else 1.0

    @handles(Match)
    def match(self, node: Match) -> Scorer:
        terms = _tokens(node.text)
        prefix = terms[-1] if node.prefix_last and terms else None
        analyzed = self._analyzed(node, terms)

        def score(data: Data) -> float:
            per_term = dict.fromkeys(terms, 0.0)
            for field, forms in analyzed.items():
                tokens = _indexed(data, field.field)
                counts = Counter(tokens)
                for term, form in zip(terms, forms, strict=True):
                    per_term[term] += counts[form] * field.boost
                if prefix is not None:
                    # Words the prefix only starts count for less than the word.
                    originals = (
                        _tokens(data.get(field.field))
                        if field.field in self.stemmers
                        else tokens
                    )
                    started = sum(
                        1
                        for token, form in zip(originals, tokens, strict=True)
                        if form != forms[-1] and token.startswith(prefix)
                    )
                    per_term[prefix] += started * field.boost * _PREFIX_SHARE
            found = sum(1 for value in per_term.values() if value)
            if found < node.words_needed(len(per_term)):
                return 0.0
            return sum(per_term.values())

        return score

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> Scorer:
        """Words within their typos of a word in the field: one spelled
        right counts fully, one with typos half."""
        rules = node.typos or self.typos or AUTO
        pieces = rules.per_word(node.text)
        fields = node.fields or self.default_fields

        def score(data: Data) -> float:
            total = 0.0
            for field in fields:
                counts = Counter(_tokens(data.get(field.field)))
                for word, edits in pieces:
                    for token, count in counts.items():
                        typed = spelling.distance(word, token, edits)
                        if typed <= edits:
                            share = 1.0 if typed == 0 else _TYPO_SHARE
                            total += count * field.boost * share
            return total

        return score

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> Scorer:
        words = _tokens(node.text)
        if not words:
            return lambda data: 0.0
        *complete, prefix = words
        analyzed = self._analyzed(node, complete)

        def score(data: Data) -> float:
            found = set()
            total = 0.0
            for field, forms in analyzed.items():
                originals = _tokens(data.get(field.field))
                if any(word.startswith(prefix) for word in originals):
                    total += field.boost
                if complete:
                    tokens = set(data[_STEMS].get(field.field, originals))
                    found.update(i for i, form in enumerate(forms) if form in tokens)
            return total if len(found) == len(complete) else 0.0

        return score

    @handles(ValueMatch)
    def value_match(self, node: ValueMatch) -> Scorer:
        def score(data: Data) -> float:
            value = data.get(node.field)
            values = value if isinstance(value, list | tuple) else [value]
            texts = [item for item in values if isinstance(item, str)]
            if node.value in texts:
                return node.boost
            if node.prefix and any(item.startswith(node.value) for item in texts):
                return node.boost * _PREFIX_SHARE
            return 0.0

        return score

    @handles(Everything)
    def everything(self, node: Everything) -> Scorer:
        return lambda data: 1.0

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Scorer:
        organic = self.compile(node.query)
        positions = {doc_id: position for position, doc_id in enumerate(node.ids)}

        def score(data: Data) -> float:
            position = positions.get(data.get(ID_KEY))
            if position is not None:
                return PINNED_SCORE - position
            return organic(data)

        return score

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Scorer:
        phrases = self._analyzed(node, _tokens(node.text))

        def score(data: Data) -> float:
            total = 0.0
            for field, phrase in phrases.items():
                tokens = _indexed(data, field.field)
                if phrase and any(
                    tokens[i : i + len(phrase)] == phrase for i in range(len(tokens))
                ):
                    total += field.boost
            return total

        return score


class MemoryRebuild(Rebuild["MemoryBackend"]):
    """Fill documents kept under a staging name, then put them in place."""

    def __init__(self, backend: "MemoryBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.target = staging_name(index)
        backend.store[self.target] = {}

    def upsert(self, docs: list[Document]) -> WriteResult:
        return self.backend._upsert_into(self.target, self.index, docs)

    def promote(self) -> None:
        store = self.backend.store
        store[self.index._meta.name] = store.pop(self.target)

    def abort(self) -> None:
        self.backend.store.pop(self.target, None)


def staging_name(index: type["Index"]) -> str:
    return f"{index._meta.name}#rebuild"


class MemoryBackend(BaseBackend):
    family = "memory"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_FUZZY,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_TYPO_EXACT_WORDS,
                Feature.TEXT_MINIMUM_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_KEYWORD_VALUES,
                Feature.RANKING_PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO_DISTANCE,
                Feature.RANKING_BOOST,
                Feature.TEXT_SUGGEST,
                Feature.RESULTS_COLLAPSE,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.VECTOR_NEAREST,
            }
        ),
        emulated=frozenset(
            {Feature.FACET_SEARCH, Feature.TEXT_LANGUAGE, Feature.TEXT_STEMMING}
        ),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.store: dict[str, dict[str, Stored]] = {}
        """Documents by index name (or a rebuild's staging name), then id."""

    def documents(self, index: type["Index"]) -> dict[str, Stored]:
        return self.store.setdefault(index._meta.name, {})

    def _live_target(self, index: type["Index"]) -> str:
        return index._meta.name

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        store = self.store.setdefault(target, {})
        stemmers = stemming.for_index(index, self.features)
        for doc in docs:
            store[doc.id] = Stored(doc.data, stemmers)
        return WriteResult(self.alias, len(docs))

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        store = self.store.setdefault(target, {})
        removed = sum(store.pop(doc_id, None) is not None for doc_id in ids)
        return WriteResult(self.alias, removed)

    def _clear(self, index: type["Index"]) -> WriteResult:
        removed = len(self.store.pop(index._meta.name, {}))
        return WriteResult(self.alias, removed)

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        documents: Counter[str] = Counter()
        for data in self.documents(index).values():
            documents.update(
                {
                    token.lower()
                    for name in fields
                    for value in stored_values(data.get(name))
                    for token in WORD.findall(str(value))
                }
            )
        return {
            word: {
                term: count
                for term, count in documents.items()
                if abs(len(term) - len(word)) <= spelling.max_distance(word)
            }
            for word in words
        }

    def _start_rebuild(self, index: type["Index"]) -> Rebuild[Any]:
        return MemoryRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        staging = staging_name(index)
        return staging if staging in self.store else None

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        filters = PredicateCompiler()
        stemmers = stemming.for_index(index, self.features)
        similarities = {
            name: field.similarity
            for name, field in index.get_fields().items()
            if isinstance(field, VectorField)
        }
        scorer = (
            TextCompiler(
                index.searchable_fields(),
                stemmers,
                similarities,
                typos.for_index(index),
            ).compile(spec.query)
            if spec.query is not None
            else None
        )
        predicates = [filters.compile(node) for node in spec.filters]

        matched: list[Row] = []
        for doc_id, data in self.documents(index).items():
            view = {**data, ID_KEY: doc_id, _STEMS: data.stems if stemmers else {}}
            score = scorer(view) if scorer is not None else None
            if score is not None and score <= 0:
                continue
            if all(predicate(view) for predicate in predicates):
                matched.append((doc_id, data, score))
        if spec.boosts:
            now = dt.datetime.now(dt.UTC)
            matched = [
                (
                    doc_id,
                    data,
                    (1.0 if score is None else score)
                    * ranking.multiplier(spec.boosts, data, now),
                )
                for doc_id, data, score in matched
            ]
        nearest = vectors.find_nearest(spec.query)
        if nearest is not None:
            # Filters first, then the k closest (pinned documents come on top).
            pins = spec.query.ids if isinstance(spec.query, Pinned) else ()
            matched.sort(key=lambda row: -(row[2] or 0.0))
            matched = matched[: nearest.k + len(pins)]

        selections = {
            facet.field: filters.compile(selection)
            for facet in spec.facets
            if isinstance(facet, TermsFacet)
            and (selection := facet.selection()) is not None
        }
        rows = [
            row
            for row in matched
            if all(select(row[1]) for select in selections.values())
        ]
        facet_results = {
            facet.field: self._facet(facet, matched, selections)
            for facet in spec.facets
        }

        keys = [(_sort_name(sort), sort.descending) for sort in spec.sort] or (
            [(SCORE, True)] if by_score(spec) else []
        )
        fields = {
            name: index.get_field(name)
            for name, _ in keys
            if name != SCORE and not name.startswith(GEO_KEY)
        }
        compare = functools.cmp_to_key(lambda a, b: _compare(a[0], b[0], keys))
        ordered = sorted(((self._key(row, keys), row) for row in rows), key=compare)
        if spec.after is not None:
            after = self._decode_key(spec.after, keys, fields)
            ordered = [item for item in ordered if _compare(item[0], after, keys) > 0]

        total = len(rows)
        if spec.collapse is not None:
            ordered = self._collapsed(ordered, spec.collapse)
            total = len(ordered)
        start = 0 if spec.after is not None else (spec.page - 1) * spec.page_size
        page = ordered[start : start + spec.page_size]
        terms, prefixes = self._query_terms(spec.query)
        typed = highlight.Typed.of(spec.query)
        hits = tuple(
            Hit(
                id=doc_id,
                doc=index.from_document(Document(doc_id, data)),
                score=score,
                highlights=self._highlights(
                    data,
                    spec.highlight,
                    terms,
                    prefixes,
                    stemmers,
                    typed,
                    spec.snippets,
                ),
                sort_key=self._encode_key(key, keys, fields),
            )
            for key, (doc_id, data, score) in page
        )
        return Results(
            index=index,
            spec=spec,
            hits=hits,
            total=total,
            facets=FacetResults(facet_results),
            raw={"matched": len(matched)},
        )

    def _facet(
        self,
        facet: Facet,
        matched: list[Row],
        selections: dict[str, Predicate],
    ) -> FacetResult:
        own_excluded = isinstance(facet, TermsFacet) and facet.multi
        active = [
            select
            for field, select in selections.items()
            if not (own_excluded and field == facet.field)
        ]
        counts: Counter[Any] = Counter()
        seen: list[Any] = []
        for _, data, _ in matched:
            if not all(select(data) for select in active):
                continue
            values = stored_values(data.get(facet.field))
            seen.extend(comparable(value) for value in values)
            if isinstance(facet, RangeFacet):
                values = [
                    bounds
                    for bounds in facet.ranges
                    if any(_in_range(value, bounds) for value in values)
                ]
            elif isinstance(facet, HistogramFacet):
                values = [self._bucket(value, facet.interval) for value in values]
            counts.update(set(values))

        if isinstance(facet, TermsFacet):
            ordered = sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))
            ordered = ordered[: facet.size]
            selected = set(facet.selected)
            for value in selected - {value for value, _ in ordered}:
                ordered.append((value, counts.get(value, 0)))
            return FacetResult(
                facet.field,
                tuple(
                    Bucket(value, count, value in selected) for value, count in ordered
                ),
            )
        stats = Stats(min(seen, default=None), max(seen, default=None))
        if isinstance(facet, StatsFacet):
            return FacetResult(facet.field, (), stats)
        if isinstance(facet, RangeFacet):
            return FacetResult(
                facet.field,
                tuple(Bucket(bounds, counts[bounds]) for bounds in facet.ranges),
                stats if facet.stats else None,
            )
        return FacetResult(
            facet.field,
            tuple(Bucket(value, count) for value, count in sorted(counts.items())),
        )

    @staticmethod
    def _bucket(value: Any, interval: float | CalendarInterval) -> Any:
        if not isinstance(interval, CalendarInterval):
            return math.floor(value / interval) * interval
        if isinstance(value, dt.datetime):
            # Days, weeks and months in UTC, as the engines count them.
            return interval.start(comparable(value).date())
        return interval.start(value)

    @staticmethod
    def _collapsed(ordered: list[Any], field: str) -> list[Any]:
        """The first (best) item per value of ``field``; no value: its own group."""
        seen: set[Any] = set()
        kept = []
        for item in ordered:
            doc_id, data, _ = item[1]
            group = data.get(field)
            key = ("value", group) if group is not None else ("doc", doc_id)
            if key not in seen:
                seen.add(key)
                kept.append(item)
        return kept

    @staticmethod
    def _key(row: Row, keys: list[tuple[str, bool]]) -> tuple[Any, ...]:
        """Sort values for a row: one per sort key, then the document id."""
        doc_id, data, score = row
        values = [
            score
            if name == SCORE
            else _distance(data, name)
            if name.startswith(GEO_KEY)
            else comparable(data.get(name))
            for name, _ in keys
        ]
        return (*values, doc_id)

    @staticmethod
    def _encode_key(
        key: tuple[Any, ...], keys: list[tuple[str, bool]], fields: dict[str, Any]
    ) -> tuple[Any, ...]:
        encoded = [
            value if name not in fields else fields[name].to_json(value)
            for (name, _), value in zip(keys, key, strict=False)
        ]
        return (*encoded, key[-1])

    @staticmethod
    def _decode_key(
        key: tuple[Any, ...], keys: list[tuple[str, bool]], fields: dict[str, Any]
    ) -> tuple[Any, ...]:
        if len(key) != len(keys) + 1:
            raise InvalidCursor("This cursor doesn't match the search's sort.")
        decoded = [
            value if name not in fields else comparable(fields[name].from_json(value))
            for (name, _), value in zip(keys, key, strict=False)
        ]
        return (*decoded, str(key[-1]))

    @staticmethod
    def _query_terms(node: Node | None) -> tuple[set[str], set[str]]:
        """Words to highlight whole, and prefixes (autocomplete's last word)."""
        terms: set[str] = set()
        prefixes: set[str] = set()
        for text_node in node.walk() if node is not None else ():
            if not isinstance(text_node, TextNode):
                continue
            words = _tokens(text_node.text)
            prefixed = isinstance(text_node, Autocomplete) or (
                isinstance(text_node, Match) and text_node.prefix_last
            )
            if prefixed and words:
                prefixes.add(words[-1])
                if isinstance(text_node, Autocomplete):
                    words.pop()
            terms.update(words)
        return terms, prefixes

    @staticmethod
    def _highlights(
        data: Data,
        fields: tuple[str, ...],
        terms: set[str],
        prefixes: set[str],
        stemmers: dict[str, stemming.Stem],
        typed: highlight.Typed,
        snippets: highlight.Snippets | None = None,
    ) -> Highlights:
        if not terms and not prefixes:
            return {}

        result: dict[str, tuple[str, ...]] = {}
        for name in fields:
            stem = stemmers.get(name, stemming.unchanged)
            forms = {stem(term) for term in terms}

            def matches(word: str) -> bool:
                word = word.lower()
                return stem(word) in forms or any(word.startswith(p) for p in prefixes)

            fragments = []
            for value in stored_values(data.get(name)):
                text = str(value)
                marked = WORD.sub(
                    lambda m: (
                        f"{highlight.START}{m.group()}{highlight.END}"
                        if matches(m.group())
                        else m.group()
                    ),
                    text,
                )
                if marked != text:
                    fragments.extend(highlight.fragments(marked, snippets, typed))
            if fragments:
                result[name] = tuple(fragments)
        return result
