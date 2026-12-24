"""A pure-Python backend for tests and as the reference implementation.

It favours obvious semantics over speed: every search scans every document.
Scoring is a simple weighted term count, enough to make relevance ordering
testable without pretending to be BM25.
"""

import datetime as dt
import functools
import heapq
import math
import re
from collections import Counter
from collections.abc import Callable, Mapping
from decimal import Decimal
from itertools import chain
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import vectors
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.base.facet_values import ValuePage, value_matches
from python_sift.backends.base.features import Feature, Features
from python_sift.backends.base.pinning import pin_score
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
    condition_factor,
    haversine_km,
    stored_values,
)
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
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
from python_sift.text.readers import (
    AnalyzedReader,
    Reader,
    Typed,
    Words,
    plain_words,
    typed_words,
)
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


_PLAIN = Reader()


def readers_for(index: type["Index"], features: Features) -> dict[str, Reader]:
    """The fields that don't just match words as written."""
    readers = {
        name: Reader(stem) for name, stem in stemming.for_index(index, features).items()
    }
    if features.has(Feature.TEXT_ANALYZERS):
        for name, declared in index.get_fields().items():
            if declared.searchable and (analyzer := declared.element.analyzer):
                readers[name] = AnalyzedReader(analyzer)
    return readers


class Stored(dict[str, Any]):
    """Keep analyzed text alongside, but not in, the document returned to
    callers."""

    def __init__(self, data: Data, readers: Mapping[str, Reader]) -> None:
        super().__init__(data)
        self.words = {
            name: reader.stored(data.get(name)) for name, reader in readers.items()
        }


_WORDS = "\x00words"


def _indexed(data: Data, name: str) -> Words:
    words = data[_WORDS].get(name)
    return words if words is not None else _PLAIN.stored(data.get(name))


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
        readers: Mapping[str, Reader],
        similarities: Mapping[str, Similarity] | None = None,
        typos: Typos | None = None,
    ) -> None:
        self.default_fields = default_fields
        self.readers = readers
        self.similarities = similarities or {}
        self.typos = typos
        """The index's typo rules, for searches without their own."""

    def _typed(self, node: TextNode) -> dict[FieldBoost, list[Typed]]:
        return {
            boost: self.readers.get(boost.field, _PLAIN).typed(node.text)
            for boost in node.fields or self.default_fields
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
        typed = self._typed(node)
        words, left_out = typed_words(node.text, typed.values())
        needed = node.words_needed(len(words))

        def score(data: Data) -> float:
            found = set(left_out)
            total = 0.0
            for boost, pieces in typed.items():
                indexed = _indexed(data, boost.field)
                for position, piece in enumerate(pieces, 1):
                    count: float = indexed.count(piece)
                    if node.prefix_last and position == len(pieces):
                        # Words the prefix only starts count for less than the word.
                        count += _PREFIX_SHARE * sum(
                            1
                            for word, originals in indexed.pieces
                            if piece.begins(originals) and not piece.is_word(word)
                        )
                    if count:
                        found |= piece.words
                        total += count * boost.boost
            return total if len(found) >= needed else 0.0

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
                counts = Counter(plain_words(data.get(field.field)))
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
        typed = self._typed(node)
        words, left_out = typed_words(node.text, typed.values())

        def score(data: Data) -> float:
            found = set(left_out)
            total = 0.0
            for boost, pieces in typed.items():
                if not pieces:
                    continue
                *complete, last = pieces
                indexed = _indexed(data, boost.field)
                if any(last.begins(originals) for _, originals in indexed.pieces):
                    found |= last.words
                    total += boost.boost
                for piece in complete:
                    if indexed.count(piece):
                        found |= piece.words
            return total if found >= words else 0.0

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
                return pin_score(position)
            return organic(data)

        return score

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Scorer:
        phrases = self._typed(node)

        def score(data: Data) -> float:
            return sum(
                boost.boost
                for boost, phrase in phrases.items()
                if _indexed(data, boost.field).has_phrase(phrase)
            )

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
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_BOOST_SCORE,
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
            {
                Feature.FACET_SEARCH,
                Feature.TEXT_ANALYZERS,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
            }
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
        readers = readers_for(index, self.features)
        for doc in docs:
            store[doc.id] = Stored(doc.data, readers)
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
        readers = readers_for(index, self.features)
        similarities = {
            name: field.similarity
            for name, field in index.get_fields().items()
            if isinstance(field, VectorField)
        }
        compiler = TextCompiler(
            index.searchable_fields(), readers, similarities, typos.for_index(index)
        )
        scorer = compiler.compile(spec.query) if spec.query is not None else None
        predicates = [filters.compile(node) for node in spec.filters]

        matched: list[Row] = []
        for doc_id, data in self.documents(index).items():
            view = {**data, ID_KEY: doc_id, _WORDS: data.words if readers else {}}
            score = scorer(view) if scorer is not None else None
            if score is not None and score <= 0:
                continue
            if all(predicate(view) for predicate in predicates):
                matched.append((doc_id, data, score))
        pins, query = ranking.without_pins(spec.query)
        nearest = vectors.find_nearest(spec.query)
        if nearest is not None:
            # Filters first, then the k closest by their vectors alone: pins
            # come on top of those, and boosts only order them.
            closeness = compiler.compile(nearest)
            near = [
                (-close, doc_id)
                for doc_id, data, _ in matched
                if (close := closeness(data)) > 0
            ]
            kept = {*pins, *(doc_id for _, doc_id in heapq.nsmallest(nearest.k, near))}
            matched = [row for row in matched if row[0] in kept]
        if spec.boosts:
            now = dt.datetime.now(dt.UTC)
            scored = not ranking.unscored(query)
            conditional = condition_factor(spec.boosts)
            matched = [
                (doc_id, data, score)
                if doc_id in pins
                else (
                    doc_id,
                    data,
                    (score if scored and score is not None else 1.0)
                    * ranking.multiplier(spec.boosts, data, now)
                    * conditional({**data, ID_KEY: doc_id}),
                )
                for doc_id, data, score in matched
            ]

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
            facet.field: self.count_facet(facet, matched, selections)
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
        typed = highlight.Typed.of(spec.query)
        wanted = {
            name: self._wanted(spec.query, readers.get(name, _PLAIN))
            for name in spec.highlight
        }
        hits = tuple(
            Hit(
                id=doc_id,
                doc=index.from_document(Document(doc_id, data)),
                score=score,
                highlights=self._highlights(
                    data, wanted, readers, typed, spec.snippets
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

    @classmethod
    def count_facet(
        cls,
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
        if isinstance(facet, ConditionsFacet):
            tests = [PredicateCompiler().compile(node) for node in facet.conditions]
            met = [
                {**data, ID_KEY: doc_id}
                for doc_id, data, _ in matched
                if all(select(data) for select in active)
            ]
            return FacetResult(
                facet.field,
                tuple(Bucket(n, sum(map(test, met))) for n, test in enumerate(tests)),
            )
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
                values = [cls._bucket(value, facet.interval) for value in values]
            counts.update(set(values))

        if isinstance(facet, TermsFacet):
            if isinstance(facet, ValuePage):
                counts = Counter(
                    {v: n for v, n in counts.items() if value_matches(v, facet.prefix)}
                )
            ordered = sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))
            ordered = ordered[: facet.size]
            selected = set(facet.selected)
            shown = {value for value, _ in ordered}
            for value in dict.fromkeys(facet.selected):
                if value not in shown:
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
            if (
                isinstance(value, Decimal)
                or isinstance(interval, float)
                and not interval.is_integer()
            ):
                # Binary division can put 0.3 in the 0.2 bucket at width 0.1.
                width = Decimal(str(interval))
                lower = math.floor(Decimal(str(value)) / width) * width
                return lower if isinstance(value, Decimal) else float(lower)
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
    def _wanted(node: Node | None, reader: Reader) -> tuple[list[Typed], list[Typed]]:
        """What to highlight whole, and as a prefix (autocomplete's last word)."""
        whole: list[Typed] = []
        prefixes: list[Typed] = []
        for text_node in node.walk() if node is not None else ():
            if not isinstance(text_node, TextNode):
                continue
            pieces = reader.typed(text_node.text)
            prefixed = isinstance(text_node, Autocomplete) or (
                isinstance(text_node, Match) and text_node.prefix_last
            )
            if prefixed and pieces:
                prefixes.append(pieces[-1])
                if isinstance(text_node, Autocomplete):
                    pieces.pop()
            whole.extend(pieces)
        return whole, prefixes

    @staticmethod
    def _highlights(
        data: Data,
        wanted: Mapping[str, tuple[list[Typed], list[Typed]]],
        readers: Mapping[str, Reader],
        typed: highlight.Typed,
        snippets: highlight.Snippets | None = None,
    ) -> Highlights:
        result: dict[str, tuple[str, ...]] = {}
        for name, (whole, prefixes) in wanted.items():
            if not whole and not prefixes:
                continue
            reader = readers.get(name, _PLAIN)
            stored = reader.stored(data.get(name))
            # A word split into parts can match separate words ("40W", "40 W"),
            # each marked, but only when they follow each other somewhere.
            matched = {
                token
                for piece in whole
                for spelled in piece.spellings
                if stored.times(spelled)
                for token in chain(*spelled)
            }

            def mark(found: re.Match[str]) -> str:
                text = found.group()
                hit = any(
                    not matched.isdisjoint(word)
                    or any(prefix.begins(originals) for prefix in prefixes)
                    for word, originals in reader.stored(text).pieces
                )
                return f"{highlight.START}{text}{highlight.END}" if hit else text

            fragments = []
            for value in stored_values(data.get(name)):
                text = str(value)
                marked = reader.pattern.sub(mark, text)
                if marked != text:
                    fragments.extend(highlight.fragments(marked, snippets, typed))
            if fragments:
                result[name] = tuple(fragments)
        return result
