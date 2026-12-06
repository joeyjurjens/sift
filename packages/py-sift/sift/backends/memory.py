"""A pure-Python backend for tests and as the reference implementation.

It favours obvious semantics over speed: every search scans every document.
Scoring is a simple weighted term count, enough to make relevance ordering
testable without pretending to be BM25.
"""

import datetime as dt
import functools
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sift.backends.base import highlight, vectors
from sift.backends.base.base import BaseBackend, Rebuild, WriteResult
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.features import Feature, Features
from sift.backends.base.pinning import PINNED_SCORE
from sift.query import ranking, spelling
from sift.query.cursor import InvalidCursor
from sift.query.facets import (
    Bucket,
    CalendarInterval,
    Facet,
    FacetResult,
    HistogramFacet,
    RangeFacet,
    Stats,
    StatsFacet,
    TermsFacet,
)
from sift.query.nodes import (
    And,
    AnyOf,
    Autocomplete,
    Compare,
    Comparison,
    DocumentIds,
    Everything,
    Exists,
    FieldBoost,
    GeoBox,
    GeoDistance,
    GeoPolygon,
    Match,
    Nearest,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Range,
    Similarity,
    StartsWith,
    TextNode,
    Within,
)
from sift.query.sorting import SCORE, by_score
from sift.results import FacetResults, Highlights, Hit, Results
from sift.schema.fields import VectorField
from sift.schema.index import Document

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Data = Mapping[str, Any]
type Predicate = Callable[[Data], bool]
type Scorer = Callable[[Data], float]
type Row = tuple[str, Data, float | None]

_WORD = re.compile(r"\w+")
ID_KEY = "\x00id"
_COMPARATORS: dict[Comparison, Callable[[Any, Any], bool]] = {
    Comparison.EQ: lambda a, b: a == b,
    Comparison.NE: lambda a, b: a != b,
    Comparison.GT: lambda a, b: a > b,
    Comparison.GTE: lambda a, b: a >= b,
    Comparison.LT: lambda a, b: a < b,
    Comparison.LTE: lambda a, b: a <= b,
}


def _tokens(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list | tuple):
        return [token for item in value for token in _tokens(item)]
    return _WORD.findall(str(value).lower())


def _values(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, list | tuple) else [value]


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
    return _haversine_km(point.lat, point.lon, float(lat), float(lon))


def _in_range(value: Any, bounds: tuple[Any, Any]) -> bool:
    lower, upper = bounds
    return (lower is None or value >= lower) and (upper is None or value < upper)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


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


class FilterCompiler(Compiler[Predicate]):
    """Compiles filter nodes to predicates over a stored document."""

    @handles(And)
    def and_(self, node: And) -> Predicate:
        parts = [self.compile(child) for child in node.children]
        return lambda data: all(part(data) for part in parts)

    @handles(Or)
    def or_(self, node: Or) -> Predicate:
        parts = [self.compile(child) for child in node.children]
        return lambda data: any(part(data) for part in parts)

    @handles(Not)
    def not_(self, node: Not) -> Predicate:
        inner = self.compile(node.child)
        return lambda data: not inner(data)

    @handles(Within)
    def within(self, node: Within) -> Predicate:
        inner = self.compile(node.child)
        prefix = f"{node.path}."

        def matches(data: Data) -> bool:
            return any(
                inner({prefix + key: value for key, value in element.items()})
                for element in data.get(node.path) or ()
            )

        return matches

    @handles(Compare)
    def compare(self, node: Compare) -> Predicate:
        compare = _COMPARATORS[node.op]
        # For multi-valued fields "!=" must hold for every value, the rest for any.
        quantifier = all if node.op is Comparison.NE else any
        return lambda data: quantifier(
            compare(v, node.value) for v in _values(data.get(node.field))
        )

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Predicate:
        wanted = set(node.values)
        return lambda data: any(v in wanted for v in _values(data.get(node.field)))

    @handles(Range)
    def range(self, node: Range) -> Predicate:
        def matches(value: Any) -> bool:
            return (node.gte is None or value >= node.gte) and (
                node.lte is None or value <= node.lte
            )

        return lambda data: any(matches(v) for v in _values(data.get(node.field)))

    @handles(Exists)
    def exists(self, node: Exists) -> Predicate:
        return lambda data: bool(_values(data.get(node.field)))

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Predicate:
        return lambda data: any(
            str(v).startswith(node.value) for v in _values(data.get(node.field))
        )

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            return (
                point is not None
                and _haversine_km(point.lat, point.lon, node.lat, node.lon) <= node.km
            )

        return matches

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            if point is None or not node.bottom <= point.lat <= node.top:
                return False
            if node.left <= node.right:
                return node.left <= point.lon <= node.right
            return point.lon >= node.left or point.lon <= node.right

        return matches

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            return point is not None and node.contains(point.lat, point.lon)

        return matches

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Predicate:
        wanted = set(node.ids)
        return lambda data: data.get(ID_KEY) in wanted

    @handles(TextNode)
    def text(self, node: TextNode) -> Predicate:
        raise TypeError("Text queries belong in search(), not filter().")


class TextCompiler(Compiler[Scorer]):
    """Compiles text nodes to scorers; a score of 0 means no match."""

    def __init__(
        self,
        default_fields: tuple[FieldBoost, ...],
        similarities: Mapping[str, Similarity] | None = None,
    ) -> None:
        self.default_fields = default_fields
        self.similarities = similarities or {}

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
        fields = node.fields or self.default_fields

        def score(data: Data) -> float:
            per_term = dict.fromkeys(terms, 0.0)
            for field in fields:
                counts = Counter(_tokens(data.get(field.field)))
                for term in terms:
                    per_term[term] += counts[term] * field.boost
            if node.operator is Operator.AND and not all(per_term.values()):
                return 0.0
            return sum(per_term.values())

        return score

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> Scorer:
        words = _tokens(node.text)
        fields = node.fields or self.default_fields
        if not words:
            return lambda data: 0.0
        *complete, prefix = words

        def score(data: Data) -> float:
            tokens = {f.field: set(_tokens(data.get(f.field))) for f in fields}
            everything = set().union(*tokens.values())
            if not all(word in everything for word in complete):
                return 0.0
            if not any(token.startswith(prefix) for token in everything):
                return 0.0
            return sum(
                f.boost
                for f in fields
                if any(token.startswith(prefix) for token in tokens[f.field])
            )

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
        phrase = " ".join(_tokens(node.text))
        fields = node.fields or self.default_fields

        def score(data: Data) -> float:
            return sum(
                field.boost
                for field in fields
                if phrase and phrase in " ".join(_tokens(data.get(field.field)))
            )

        return score


class MemoryRebuild(Rebuild):
    def __init__(self, backend: "MemoryBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.staged: dict[str, Data] = {}
        backend.rebuilds[index._meta.name] = self
        backend.note_rebuild(index, index._meta.name)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        docs = list(docs)
        self.staged.update((doc.id, dict(doc.data)) for doc in docs)
        return WriteResult(self.backend.alias, len(docs))

    def promote(self) -> None:
        self.backend._store[self.index._meta.name] = self.staged
        self._done()

    def abort(self) -> None:
        self.staged = {}
        self._done()

    def _done(self) -> None:
        self.backend.rebuilds.pop(self.index._meta.name, None)
        self.backend.note_rebuild(self.index, None)


class MemoryBackend(BaseBackend):
    family = "memory"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO,
                Feature.RANKING_BOOST,
                Feature.SUGGEST,
                Feature.COLLAPSE,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.CURSOR_PAGINATION,
                Feature.CURSOR_BY_RELEVANCE,
                Feature.VECTOR_SEARCH,
            }
        ),
        emulated=frozenset({Feature.FACET_SEARCH}),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.rebuilds: dict[str, MemoryRebuild] = {}
        self._store: dict[str, dict[str, Data]] = {}

    def documents(self, index: type["Index"]) -> dict[str, Data]:
        return self._store.setdefault(index._meta.name, {})

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        store = self.documents(index)
        for doc in docs:
            store[doc.id] = dict(doc.data)
        return WriteResult(self.alias, len(docs))

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        store = self.documents(index)
        removed = sum(store.pop(doc_id, None) is not None for doc_id in ids)
        return WriteResult(self.alias, removed)

    def _clear(self, index: type["Index"]) -> WriteResult:
        removed = len(self.documents(index))
        self._store.pop(index._meta.name, None)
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
                    for value in _values(data.get(name))
                    for token in _WORD.findall(str(value))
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

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return MemoryRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return index._meta.name if index._meta.name in self.rebuilds else None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        rebuild = self.rebuilds.get(target)
        if rebuild is not None:
            rebuild.staged.update((doc.id, dict(doc.data)) for doc in docs)
        return WriteResult(self.alias, len(docs))

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        rebuild = self.rebuilds.get(target)
        if rebuild is not None:
            for doc_id in ids:
                rebuild.staged.pop(doc_id, None)
        return WriteResult(self.alias, len(ids))

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        filters = FilterCompiler()
        similarities = {
            name: field.similarity
            for name, field in index.get_fields().items()
            if isinstance(field, VectorField)
        }
        scorer = (
            TextCompiler(index.searchable_fields(), similarities).compile(spec.query)
            if spec.query is not None
            else None
        )
        predicates = [filters.compile(node) for node in spec.filters]

        matched: list[Row] = []
        for doc_id, data in self.documents(index).items():
            view = {**data, ID_KEY: doc_id}  # lets id filters and pinning see the id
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
        hits = tuple(
            Hit(
                id=doc_id,
                doc=index.from_document(Document(doc_id, data)),
                score=score,
                highlights=self._highlights(
                    data, spec.highlight, terms, prefixes, spec.snippets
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
            values = _values(data.get(facet.field))
            seen.extend(values)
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
        day = value.date() if isinstance(value, dt.datetime) else value
        match interval:
            case CalendarInterval.DAY:
                return day
            case CalendarInterval.WEEK:
                return day - dt.timedelta(days=day.weekday())
            case CalendarInterval.MONTH:
                return day.replace(day=1)
            case CalendarInterval.YEAR:
                return day.replace(month=1, day=1)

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
            else data.get(name)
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
            value if name not in fields else fields[name].from_json(value)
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
            if isinstance(text_node, Autocomplete) and words:
                prefixes.add(words.pop())
            terms.update(words)
        return terms, prefixes

    @staticmethod
    def _highlights(
        data: Data,
        fields: tuple[str, ...],
        terms: set[str],
        prefixes: set[str],
        snippets: highlight.Snippets | None = None,
    ) -> Highlights:
        if not terms and not prefixes:
            return {}

        def matches(word: str) -> bool:
            word = word.lower()
            return word in terms or any(word.startswith(prefix) for prefix in prefixes)

        result: dict[str, tuple[str, ...]] = {}
        for name in fields:
            fragments = []
            for value in _values(data.get(name)):
                text = str(value)
                marked = _WORD.sub(
                    lambda m: (
                        f"{highlight.START}{m.group()}{highlight.END}"
                        if matches(m.group())
                        else m.group()
                    ),
                    text,
                )
                if marked != text:
                    fragments.extend(highlight.fragments(marked, snippets))
            if fragments:
                result[name] = tuple(fragments)
        return result
