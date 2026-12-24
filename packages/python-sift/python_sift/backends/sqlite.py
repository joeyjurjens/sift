"""SQLite full-text search with FTS5, on tables shared by every index
(``pip install python-sift[sql]``).

A documents table holds each prepared document as JSON; an FTS5 table holds
the searchable fields and their word forms, so text can be matched per field
and ranked with BM25 times that field's boost. Filters, facets and sorting
read the JSON with SQLite's JSON functions.

The backend creates its tables in ``setup()``, so indexes never need
migrations. Geo distance, histogram bucketing and vector scoring use small
Python functions registered on each connection, so no optional SQLite math
build is needed.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {
                "url": "sqlite:///search.db",   # or "engine": engine
                "tokenize": "porter unicode61",  # FTS5 tokenizer
            },
        },
    }

With Django, use ``django_sift.backends.sqlite.SQLiteBackend``, which runs on
a Django database instead.
"""

import datetime as dt
import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateTable
from sqlalchemy.sql.selectable import TableValuedAlias

from python_sift.backends.base import vectors
from python_sift.backends.base.compiler import handles
from python_sift.backends.base.features import Feature, Features
from python_sift.backends.sql import sqlite_analysis, sqlite_stems
from python_sift.backends.sql.base import (
    NUMERIC,
    Condition,
    Expr,
    SqlBackend,
    SqlTextCompiler,
    TextPart,
)
from python_sift.backends.sql.connection import SqlConnection
from python_sift.display import highlight
from python_sift.exceptions import ConfigurationError
from python_sift.query import spelling, typos
from python_sift.query.evaluate import haversine_km
from python_sift.query.facets import CalendarInterval, HistogramFacet
from python_sift.query.nodes import (
    Autocomplete,
    FieldBoost,
    Fuzzy,
    Match,
    Nearest,
    Node,
    Operator,
    Phrase,
    Similarity,
)
from python_sift.query.ranking import Boost, DistanceBoost, ValueBoost
from python_sift.schema.fields import Field, VectorField
from python_sift.schema.index import Document
from python_sift.text import stemming
from python_sift.text.analysis import Analyzer
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.schema.index import Index

# FTS rows of a document get rowids ``document id * _FIELDS + field position``,
# so a document's rows can be replaced by rowid range instead of a table scan.
_FIELDS = 64
# SQLite caps the number of parameters per statement.
_DELETE_BATCH = 500
# SQLite caps the selects in one compound select (SQLITE_MAX_COMPOUND_SELECT).
_COMPOUND_SELECTS = 500
_CANT_RUN = re.compile(
    "too (many|large|big|long|complex)|syntax error|no such|overflow"
)
_TYPO_SHARE = 0.5
"""What a word with typos counts for against one spelled right."""


def _distance_km(lat1: Any, lon1: Any, lat2: float, lon2: float) -> float | None:
    if lat1 is None or lon1 is None:
        return None
    return haversine_km(lat1, lon1, lat2, lon2)


def _floor_bucket(value: Any, interval: float) -> float | None:
    return None if value is None else math.floor(float(value) / interval) * interval


def _vector_score(similarity: str, stored: str | None, query: str) -> float | None:
    if stored is None:
        return None
    return vectors.score(Similarity(similarity), json.loads(stored), json.loads(query))


def _boost(value: Any, weight: float, half_life: float | None, kind: str) -> float:
    if value is None:
        return 0.0
    if kind == "geo_point":
        assert half_life is not None
        return weight * 0.5 ** (value / half_life)
    if kind == "date":
        value = dt.date.fromisoformat(value)
    elif kind == "datetime":
        value = dt.datetime.fromisoformat(value)
    return Boost("", weight, half_life).factor(value)


def register_functions(dbapi_connection: Any) -> None:
    dbapi_connection.create_function("sift_boost", 4, _boost)
    dbapi_connection.create_function(
        "sift_distance_km", 4, _distance_km, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_floor_bucket", 2, _floor_bucket, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_vector_score", 3, _vector_score, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_typos", 3, spelling.distance, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_restore_marks", 3, sqlite_stems.restore, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_analyzed_marks", 3, sqlite_analysis.restore, deterministic=True
    )
    dbapi_connection.create_function(
        "sift_has_phrase", 3, sqlite_analysis.has_phrase, deterministic=True
    )


def _path(name: str) -> str:
    # Quoted, so sub-field names like "author.name" are one key, not a path.
    return f'$."{name}"'


type Expressions = dict[str | None, str]
"""FTS5 expressions: the original words (None), plus each field's stems or
analyzer tokens. Fields with an analyzer match only their own tokens."""


def _any(
    terms: Sequence[Expressions],
    analyzers: Mapping[str, Analyzer] | None = None,
    *,
    near: bool = False,
) -> Expressions:
    by_field = defaultdict(list)
    for term in terms:
        for field, expression in term.items():
            by_field[field].append(expression)
    expressions = {}
    for name, parts in by_field.items():
        # A single analyzer token may cover several words in another field.
        # Count it only once in the score.
        if analyzers and name in analyzers:
            parts = list(dict.fromkeys(parts))
        if near and len(parts) > 1:
            parts.extend(_proximity(parts))
        expressions[name] = " OR ".join(parts)
    return expressions


def _proximity(parts: list[str]) -> list[str]:
    # NEAR takes phrases, not OR groups. Use one spelling per word (the
    # prefix when offered), without multiplying out analyzer alternatives.
    words = dict.fromkeys(part.rpartition(" OR ")[2] for part in parts)
    if len(words) < 2:
        return []
    # BM25 counts each matching phrase again. Both windows are subsets of
    # the ordinary OR, so they can add score but never add a hit. FTS5 counts
    # the intervening query words too, even when the words are consecutive.
    between = len(words) - 2
    phrases = " ".join(words)
    return [f"NEAR({phrases}, {between + gap})" for gap in (0, 3)]


@dataclass(frozen=True)
class Marks:
    """Highlights of what the FTS5 expressions match."""

    backend: "SQLiteBackend"
    expressions: Expressions
    analyzers: dict[str, Analyzer]
    phrase: str | None = None

    def __call__(self, name: str) -> Expr:
        if analyzer := self.analyzers.get(name):
            if name not in self.expressions:
                return sa.null()
            marks = sa.func.sift_analyzed_marks(
                self._marked(sqlite_analysis.field(name), self.expressions[name]),
                sa.func.json_quote(self.backend.scalar(name)),
                sqlite_analysis.recipe(analyzer),
            )
            if self.phrase is not None and sqlite_analysis.needs_positions(analyzer):
                matches = self.backend.has_phrase(name, analyzer, self.phrase)
                return sa.case((matches, marks))
            return marks
        if None not in self.expressions:
            return sa.null()
        original = self._marked(name, self.expressions[None])
        if name not in self.expressions:
            return original
        return sa.func.sift_restore_marks(
            self._marked(sqlite_stems.field(name), self.expressions[name]),
            original,
            sa.func.json_quote(self.backend.scalar(name)),
        )

    def _marked(self, name: str, expression: str) -> Expr:
        fts, table = self.backend.fts, self.backend.table
        marked = sa.func.highlight(
            sa.literal_column(self.backend.fts_name), 3, highlight.START, highlight.END
        )
        return (
            sa.select(marked)
            .where(
                fts.c.content.op("MATCH", is_comparison=True)(expression),
                fts.c.index_name == table.c.index_name,
                fts.c.doc_id == table.c.doc_id,
                fts.c.field == name,
            )
            .scalar_subquery()
        )

    def __or__(self, other: "Marks") -> "Marks":
        return replace(
            self, expressions=_any([self.expressions, other.expressions]), phrase=None
        )


class TextCompiler(SqlTextCompiler["SQLiteBackend"]):
    """Text nodes as joined, scored FTS5 subqueries.

    Each text node becomes a subquery ``(doc_id, score)`` that the main query
    LEFT JOINs; boolean logic then works on whether a document has a row in
    each subquery, and the rank is the sum of their scores.

    Each FTS row has just one field: words that must all match get a
    subquery each, so they may be found in different fields.
    """

    def __init__(
        self, backend: "SQLiteBackend", index: type["Index"], candidates: Condition
    ) -> None:
        super().__init__(backend, index, candidates)
        self.joins: list[sa.Subquery] = []
        self.stemmers = stemming.for_index(
            index, backend.features, native=backend.native_language
        )
        self.analyzers = sqlite_analysis.for_index(index, backend.features)

    def _words(self, text: str) -> Expressions:
        # A caller can ask for highlights in a field the search didn't read.
        found: Expressions = {None: f'"{text}"'}
        for name, stem in self.stemmers.items():
            if name not in self.analyzers:
                found[name] = f'"{sqlite_stems.forms(text, stem)}"'
        return found

    def _matching(
        self, fts: Any, fields: tuple[FieldBoost, ...], expressions: Expressions
    ) -> list[Condition]:
        # One FTS lookup per distinct expression, not one per field.
        by_expression = defaultdict(list)
        for field in fields:
            name = field.field
            if name in self.analyzers:
                if name in expressions:
                    by_expression[expressions[name]].append(sqlite_analysis.field(name))
                continue
            if None in expressions:
                by_expression[expressions[None]].append(name)
            if name in expressions:
                by_expression[expressions[name]].append(sqlite_stems.field(name))
        return [
            sa.or_(
                *(
                    sa.and_(
                        fts.c.content.op("MATCH", is_comparison=True)(expression),
                        fts.c.field.in_(names),
                    )
                    for expression, names in by_expression.items()
                )
            ),
            fts.c.index_name == self.index._meta.name,
        ]

    def _subquery(
        self,
        fields: tuple[FieldBoost, ...],
        expressions: Expressions,
        *,
        within: Sequence[sa.Select[Any] | sa.CompoundSelect[Any]] = (),
        phrase: str | None = None,
    ) -> TextPart:
        """A joined subquery scoring the documents the expressions match,
        kept to the documents each of ``within`` finds."""
        if not fields or not expressions:
            return self.empty()
        fts = self.backend.fts
        weights = {
            sqlite_analysis.field(boost.field)
            if boost.field in self.analyzers
            else boost.field: boost.boost
            for boost in fields
        }
        forms = {
            sqlite_stems.field(boost.field): boost.boost
            for boost in fields
            if boost.field in expressions and boost.field not in self.analyzers
        }
        boosts = sa.case(weights | forms, value=fts.c.field, else_=0)
        # FTS5's rank column is BM25 (lower is better); unlike bm25() it may
        # be aggregated.
        score = -fts.c.rank * boosts
        matching = [
            *self._matching(fts, fields, expressions),
            *(fts.c.doc_id.in_(found) for found in within),
        ]
        if phrase is not None:
            table = self.backend.table
            for boost in fields:
                name = boost.field
                analyzer = self.analyzers.get(name)
                if analyzer is None or not sqlite_analysis.needs_positions(analyzer):
                    continue
                verified = (
                    sa.select(self.backend.has_phrase(name, analyzer, phrase))
                    .where(
                        table.c.index_name == fts.c.index_name,
                        table.c.doc_id == fts.c.doc_id,
                    )
                    .scalar_subquery()
                )
                matching.append(
                    sa.or_(fts.c.field != sqlite_analysis.field(name), verified)
                )
        if forms:
            # The original and its stems have opposite rowids. Count only
            # the better score for a field that matched through both rows.
            best = (
                sa.select(fts.c.doc_id, sa.func.max(score).label("score"))
                .where(*matching)
                .group_by(fts.c.doc_id, sa.func.abs(fts.c.rowid))
                .subquery()
            )
            scored = sa.select(
                best.c.doc_id, sa.func.sum(best.c.score).label("score")
            ).group_by(best.c.doc_id)
        else:
            scored = (
                sa.select(fts.c.doc_id, sa.func.sum(score).label("score"))
                .where(*matching)
                .group_by(fts.c.doc_id)
            )
        subquery = scored.subquery(f"t{len(self.joins)}")
        self.joins.append(subquery)
        return TextPart(
            subquery.c.doc_id.is_not(None),
            sa.func.coalesce(subquery.c.score, 0),
        )

    def _every_term(
        self,
        terms: list[Expressions],
        across: tuple[FieldBoost, ...],
    ) -> list[sa.CompoundSelect[Any]]:
        """Documents with every term, each in any of the searched fields.

        One joined subquery scores the terms together, kept to the documents
        found by an INTERSECT of a lookup per term: a joined subquery per term
        would stop at SQLite's 64 tables in a join.
        """
        if len(terms) == 1:
            return []
        lookups = []
        for term in terms:
            fts = self.backend.fts.alias()
            lookups.append(
                sa.select(fts.c.doc_id).where(*self._matching(fts, across, term))
            )
        return [
            sa.intersect(*lookups[start : start + _COMPOUND_SELECTS])
            for start in range(0, len(lookups), _COMPOUND_SELECTS)
        ]

    def _ordinary(self, node: Match | Autocomplete | Phrase) -> dict[int, Expressions]:
        words = {m.start(): m.group() for m in WORD.finditer(node.text)}
        if not words:
            return {}
        if isinstance(node, Phrase):
            return {0: self._words(" ".join(words.values()))}
        ordinary = {start: self._words(word) for start, word in words.items()}
        last = next(reversed(words))
        if isinstance(node, Autocomplete):
            ordinary[last] = {None: f'"{words[last]}"*'}
        elif node.prefix_last:
            # The whole word scores as well as the prefix, so it ranks first.
            ordinary[last] = _any([ordinary[last], {None: f'"{words[last]}"*'}])
        return ordinary

    @handles(Match, Autocomplete, Phrase)
    def match(self, node: Match | Autocomplete | Phrase) -> TextPart:
        fields = self.fields_of(node)
        by_position = self._ordinary(node)
        ordinary = tuple(by_position)
        tokenizers = {
            analyzer.tokenizer.kind
            if (analyzer := self.analyzers.get(field.field))
            else "standard"
            for field in fields
        }
        positions = {}
        for name, analyzer in self.analyzers.items():
            expressions = sqlite_analysis.expressions(
                analyzer, node, mixed=len(tokenizers) > 1
            )
            positions[name] = tuple(expressions)
            for position, expression in expressions.items():
                by_position.setdefault(position, {})[name] = expression

        # A field that drops a stopword only has to match the remaining
        # words, but those may still be found across all searched fields.
        selected = defaultdict(list)
        for field in fields:
            if kept := positions.get(field.field, ordinary):
                selected[kept].append(field)
        if not selected:
            return self.empty()
        phrase = node.text if isinstance(node, Phrase) else None
        parts = []
        for kept, read in selected.items():
            terms = [by_position[pos] for pos in kept]
            within: Sequence[sa.Select[Any] | sa.CompoundSelect[Any]] = ()
            if isinstance(node, Autocomplete) or (
                isinstance(node, Match) and node.operator is Operator.AND
            ):
                within = self._every_term(terms, fields)
            elif isinstance(node, Match) and node.at_least is not None:
                within = [
                    self._enough_terms(terms, fields, node.words_needed(len(terms)))
                ]
            parts.append(
                self._subquery(
                    tuple(read),
                    _any(terms, self.analyzers, near=isinstance(node, Match)),
                    within=within,
                    phrase=phrase,
                )
            )
        result = parts[0] if len(parts) == 1 else self.combine(parts, sa.or_)
        result.highlight = Marks(
            self.backend,
            _any(list(by_position.values()), self.analyzers),
            self.analyzers,
            phrase,
        )
        return result

    def _enough_terms(
        self,
        terms: list[Expressions],
        across: tuple[FieldBoost, ...],
        needed: int,
    ) -> sa.Select[Any]:
        """Documents with at least ``needed`` of the terms, each in any of
        the searched fields: a lookup per term, counted per document."""
        lookups = []
        for position, term in enumerate(terms):
            fts = self.backend.fts.alias()
            lookups.append(
                sa.select(fts.c.doc_id, sa.literal(position).label("term")).where(
                    *self._matching(fts, across, term)
                )
            )
        found = sa.union(*lookups).subquery()
        return (
            sa.select(found.c.doc_id)
            .group_by(found.c.doc_id)
            .having(sa.func.count(sa.distinct(found.c.term)) >= needed)
        )

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> TextPart:
        """Words within their typos of an indexed word, found through
        FTS5's vocabulary (SQLite has no typo tolerance of its own): one
        spelled right counts fully, one with typos half.

        With a stemming tokenizer (``porter``) the vocabulary holds stems,
        which a typed word is compared with as typed.
        """
        fields = self.fields_of(node)
        rules = typos.for_search(self.index, node) or typos.AUTO
        pieces = rules.per_word(node.text)
        if not fields or not pieces:
            return self.empty()
        backend = self.backend
        terms = sa.table(f"{backend.fts_name}_terms", sa.column("term", sa.Text()))
        vocab = sa.table(
            f"{backend.fts_name}_vocab", sa.column("term", sa.Text()), sa.column("doc")
        )
        fts = backend.fts

        def near(word: str, edits: int) -> Condition:
            if not edits:
                return vocab.c.term == word
            close = sa.select(terms.c.term).where(
                sa.func.length(terms.c.term).between(
                    len(word) - edits, len(word) + edits
                ),
                sa.func.sift_typos(terms.c.term, word, edits) <= edits,
            )
            return vocab.c.term.in_(close)

        boosts = sa.case(
            {boost.field: boost.boost for boost in fields}, value=fts.c.field, else_=0
        )
        typed = [word for word, _edits in pieces]
        share = sa.case((vocab.c.term.in_(typed), 1.0), else_=_TYPO_SHARE)
        subquery = (
            sa.select(fts.c.doc_id, sa.func.sum(boosts * share).label("score"))
            .select_from(vocab.join(fts, fts.c.rowid == vocab.c.doc))
            .where(
                sa.or_(*(near(word, edits) for word, edits in pieces)),
                fts.c.index_name == self.index._meta.name,
                fts.c.field.in_([boost.field for boost in fields]),
            )
            .group_by(fts.c.doc_id)
            .subquery(f"t{len(self.joins)}")
        )
        self.joins.append(subquery)
        return TextPart(
            subquery.c.doc_id.is_not(None), sa.func.coalesce(subquery.c.score, 0)
        )

    @handles(Nearest)
    def nearest(self, node: Nearest) -> TextPart:
        """The k closest among the filtered documents, scored in Python.

        A full scan: fine for the data sizes SQLite search is used for.
        """
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        stored = sa.func.json_extract(self.backend.table.c.data, _path(node.field))
        score = sa.func.sift_vector_score(
            declared.similarity.value, stored, json.dumps(node.vector)
        )
        return self.closest(node.k, stored.is_not(None), score.desc(), score)


class SQLiteBackend(SqlBackend):
    family = "sqlite"
    dialect_name = "sqlite"
    number_type = sa.Float
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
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
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_SUGGEST,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.VECTOR_NEAREST,
            }
        ),
        # Typos are found through FTS5's vocabulary by sift.
        emulated=frozenset(
            {
                Feature.FACET_SEARCH,
                Feature.TEXT_ANALYZERS,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
                Feature.TEXT_FUZZY,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_TYPO_EXACT_WORDS,
            }
        ),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.tokenize: str = self.options.get(
            "tokenize", "unicode61 remove_diacritics 2"
        )
        if "'" in self.tokenize:
            raise ConfigurationError("The FTS5 tokenize option can't contain quotes.")
        self.native_language = None
        if self.tokenize.lower().split()[:1] == ["porter"]:
            self.native_language = "en"
            self.features = replace(
                self.features,
                supported=self.features.supported | {Feature.TEXT_STEMMING},
                emulated=self.features.emulated - {Feature.TEXT_STEMMING},
            )
        self.fts_name = f"{self.table_name}_fts"
        # A virtual table: described for queries, created by setup().
        self.fts = sa.table(
            self.fts_name,
            sa.column("rowid", sa.Integer()),
            sa.column("index_name", sa.Text()),
            sa.column("doc_id", sa.Text()),
            sa.column("field", sa.Text()),
            sa.column("content", sa.Text()),
            sa.column("rank", sa.Float()),
        )

    def prepare(self, connection: SqlConnection) -> None:
        connection.on_connect(register_functions)

    def build_table(self, metadata: sa.MetaData) -> sa.Table:
        return sa.Table(
            self.table_name,
            metadata,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("index_name", sa.Text(), nullable=False),
            sa.Column("doc_id", sa.Text(), nullable=False),
            sa.Column("data", sa.Text(), nullable=False),
            sa.UniqueConstraint("index_name", "doc_id"),
            sqlite_autoincrement=True,
        )

    def refused(self, error: Exception) -> bool:
        # SQLite has one kind of error for a statement it can't run and for
        # a database that's locked.
        kinds = {kind.__name__ for kind in type(error).__mro__}
        message = str(getattr(error, "orig", None) or error)
        if "OperationalError" in kinds and _CANT_RUN.search(message):
            return True
        return super().refused(error)

    def scalar(self, name: str) -> Expr:
        return sa.func.json_extract(self.table.c.data, _path(name))

    def has_phrase(self, name: str, analyzer: Analyzer, phrase: str) -> Condition:
        return sa.func.sift_has_phrase(
            sa.func.json_quote(self.scalar(name)),
            sqlite_analysis.recipe(analyzer),
            phrase,
        )

    def list_values(self, name: str) -> TableValuedAlias:
        return sa.func.json_each(self.table.c.data, _path(name)).table_valued("value")

    def element_values(self, name: str) -> TableValuedAlias:
        return sa.func.json_each(self.table.c.data, _path(name)).table_valued("value")

    def element_value(self, element: Expr, attr: str) -> Expr:
        return sa.func.json_extract(element, _path(attr))

    def cast(self, expr: Expr, declared: Field[Any]) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(expr, sa.Float())
        return expr

    def has_value(self, name: str, is_list: bool) -> Condition:
        data = self.table.c.data
        if is_list:
            return sa.func.coalesce(sa.func.json_array_length(data, _path(name)), 0) > 0
        return sa.func.coalesce(sa.func.json_type(data, _path(name)), "null") != "null"

    def starts_with(self, expr: Expr, prefix: str) -> Condition:
        # substr() rather than LIKE: LIKE ignores ASCII case in SQLite.
        return sa.func.substr(expr, 1, len(prefix)) == prefix

    def coordinates(self, name: str) -> tuple[Expr, Expr]:
        data = self.table.c.data
        return (
            sa.func.json_extract(data, f"{_path(name)}.lat"),
            sa.func.json_extract(data, f"{_path(name)}.lon"),
        )

    def distance_km(self, name: str, lat: float, lon: float) -> Expr:
        return sa.func.sift_distance_km(*self.coordinates(name), lat, lon)

    def boost_factor(self, index: type["Index"], boost: ValueBoost) -> Expr:
        if isinstance(boost, DistanceBoost):
            distance = self.distance_km(boost.field, *boost.origin)
            return sa.func.sift_boost(
                distance, boost.weight, boost.half_life_km, "geo_point"
            )
        kind = index.get_field(boost.field).type_name
        return sa.func.sift_boost(
            self.scalar(boost.field), boost.weight, boost.half_life, kind
        )

    def compile_text(
        self, index: type["Index"], node: Node, candidates: Condition
    ) -> tuple[TextPart, sa.FromClause]:
        compiler = TextCompiler(self, index, candidates)
        part = compiler.compile(node)
        source: sa.FromClause = self.table
        for subquery in compiler.joins:
            source = source.outerjoin(
                subquery, subquery.c.doc_id == self.table.c.doc_id
            )
        return part, source

    def setup(self, index: type["Index"]) -> None:
        tokenize = self.tokenize
        if self.native_language and not self.features.has(Feature.TEXT_STEMMING):
            # A stand-in for an engine without stemming needs the tokenizer
            # underneath Porter, whose default is unicode61.
            parts = tokenize.split(maxsplit=1)
            tokenize = parts[1] if len(parts) > 1 else "unicode61"
        with self.connection.atomic():
            self.run(CreateTable(self.table, if_not_exists=True))
            try:
                # FTS5 tables have no SQLAlchemy construct.
                self.run(
                    sa.text(
                        f'CREATE VIRTUAL TABLE IF NOT EXISTS "{self.fts_name}" USING '
                        "fts5(index_name UNINDEXED, doc_id UNINDEXED, field UNINDEXED, "
                        f"content, tokenize = '{tokenize}')"
                    )
                )
                # Every indexed word, for spelling suggestions.
                self.run(
                    sa.text(
                        f'CREATE VIRTUAL TABLE IF NOT EXISTS "{self.fts_name}_vocab" '
                        f"USING fts5vocab(\"{self.fts_name}\", 'instance')"
                    )
                )
                # Each indexed word once, for words within a typo or two.
                self.run(
                    sa.text(
                        f'CREATE VIRTUAL TABLE IF NOT EXISTS "{self.fts_name}_terms" '
                        f"USING fts5vocab(\"{self.fts_name}\", 'row')"
                    )
                )
            except Exception as exc:
                if "fts5" in str(exc).lower():
                    raise ConfigurationError(
                        "This SQLite build has no FTS5, which the SQLite search "
                        "backend needs. Use a Python/SQLite build with FTS5 enabled."
                    ) from exc
                raise

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        searchable = [boost.field for boost in index.searchable_fields()]
        stemmers = stemming.for_index(index, self.features, native=self.native_language)
        analyzers = sqlite_analysis.for_index(index, self.features)
        if len(searchable) > _FIELDS:
            raise ConfigurationError(
                f"{index._meta.name} has more than {_FIELDS} searchable fields."
            )
        table, fts = self.table, self.fts
        text_rows = sa.insert(fts).values(
            rowid=sa.bindparam("rowid", type_=sa.Integer()),
            index_name=sa.bindparam("index_name", type_=sa.Text()),
            doc_id=sa.bindparam("doc_id", type_=sa.Text()),
            field=sa.bindparam("field", type_=sa.Text()),
            content=sa.bindparam("content", type_=sa.Text()),
        )
        with self.connection.atomic():
            for doc in docs:
                upsert = sqlite.insert(table).values(
                    index_name=name,
                    doc_id=doc.id,
                    data=json.dumps(index.to_json(doc.data)),
                )
                upsert = upsert.on_conflict_do_update(
                    index_elements=[table.c.index_name, table.c.doc_id],
                    set_={"data": upsert.excluded.data},
                ).returning(table.c.id)
                row_id = self.connection.execute(upsert).rows[0][0]
                self._delete_text([row_id])
                rows = []
                for position, field in enumerate(searchable):
                    if not (text := sqlite_stems.text(doc.data.get(field))):
                        continue
                    row_id_fts = row_id * _FIELDS + position
                    row = {
                        "rowid": row_id_fts,
                        "index_name": name,
                        "doc_id": doc.id,
                        "field": field,
                        "content": text,
                    }
                    rows.append(row)
                    if analyzer := analyzers.get(field):
                        extra = sqlite_analysis.field(field)
                        content = sqlite_analysis.content(analyzer, doc.data[field])
                    elif stem := stemmers.get(field):
                        extra = sqlite_stems.field(field)
                        content = sqlite_stems.forms(text, stem)
                    else:
                        continue
                    # Negative rowids mirror the original rows, keeping the
                    # full 64 fields available even if all need analysis.
                    rows.append(
                        {
                            **row,
                            "rowid": -row_id_fts,
                            "field": extra,
                            "content": content,
                        }
                    )
                self.connection.executemany(text_rows, rows)
        return len(docs)

    def _delete_text(self, row_ids: list[int]) -> None:
        fts = self.fts
        for row_id in row_ids:
            first = row_id * _FIELDS
            last = first + _FIELDS - 1
            self.run(
                sa.delete(fts).where(
                    sa.or_(
                        fts.c.rowid.between(first, last),
                        fts.c.rowid.between(-last, -first),
                    )
                )
            )

    def remove(self, name: str, ids: list[str]) -> int:
        table = self.table
        removed = 0
        with self.connection.atomic():
            for chunk in batched(ids, _DELETE_BATCH):
                matching = sa.and_(
                    table.c.index_name == name, table.c.doc_id.in_(chunk)
                )
                row_ids = [
                    row[0] for row in self.run(sa.select(table.c.id).where(matching))
                ]
                self._delete_text(row_ids)
                self.run(sa.delete(table).where(matching))
                removed += len(row_ids)
        return removed

    def remove_all(self, name: str) -> int:
        with self.connection.atomic():
            self.run(sa.delete(self.fts).where(self.fts.c.index_name == name))
            return self.connection.execute(
                sa.delete(self.table).where(self.table.c.index_name == name)
            ).rowcount

    def replace(self, name: str, staging: str) -> None:
        with self.connection.atomic():
            for table in (self.fts, self.table):
                self.run(sa.delete(table).where(table.c.index_name == name))
                self.run(
                    sa.update(table)
                    .where(table.c.index_name == staging)
                    .values(index_name=name)
                )

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Indexed words near each typed one, from FTS5's vocabulary.

        Only words starting with the same letter are considered, so the
        vocabulary is read by range rather than scanned.
        """
        vocab = sa.table(
            f"{self.fts_name}_vocab", sa.column("term", sa.Text()), sa.column("doc")
        )
        fts = self.fts
        found = {}
        for word in words:
            reach = spelling.max_distance(word)
            rows = self.run(
                sa.select(vocab.c.term, sa.func.count(sa.distinct(fts.c.doc_id)))
                .select_from(vocab.join(fts, fts.c.rowid == vocab.c.doc))
                .where(
                    vocab.c.term >= word[0],
                    vocab.c.term < chr(ord(word[0]) + 1),
                    sa.func.length(vocab.c.term).between(
                        len(word) - reach, len(word) + reach
                    ),
                    fts.c.index_name == index._meta.name,
                    fts.c.field.in_(fields),
                )
                .group_by(vocab.c.term)
            )
            found[word] = dict(rows)
        return found

    def histogram_bucket(
        self, declared: Field[Any], facet: HistogramFacet, v: Expr
    ) -> Expr:
        f = sa.func
        if isinstance(facet.interval, CalendarInterval):
            return {
                CalendarInterval.DAY: lambda: f.date(v),
                CalendarInterval.WEEK: lambda: f.date(v, "weekday 0", "-6 days"),
                CalendarInterval.MONTH: lambda: f.strftime("%Y-%m-01", v),
                CalendarInterval.YEAR: lambda: f.strftime("%Y-01-01", v),
            }[facet.interval]()
        return f.sift_floor_bucket(v, facet.interval)

    def bucket_value(
        self, declared: Field[Any], facet: HistogramFacet, value: Any
    ) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return dt.date.fromisoformat(value)
        return super().bucket_value(declared, facet, value)
