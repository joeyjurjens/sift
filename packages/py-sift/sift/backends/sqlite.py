"""SQLite full-text search with FTS5, on tables shared by every index
(``pip install py-sift[sql]``).

A documents table holds each prepared document as JSON; an FTS5 table holds
one row per searchable field of each document, so text can be matched per
field and ranked with BM25 times that field's boost. Filters, facets and
sorting read the JSON with SQLite's JSON functions.

The backend creates its tables in ``setup()``, so indexes never need
migrations. Geo distance, histogram bucketing and vector scoring use small
Python functions registered on each connection, so no optional SQLite math
build is needed.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.sqlite.SQLiteBackend",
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
from collections.abc import Mapping
from itertools import batched
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateTable

from sift.backends.base import highlight, vectors
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.features import Feature, Features
from sift.backends.sql.base import (
    NUMERIC,
    PINNED_SCORE,
    Condition,
    Expr,
    SqlBackend,
    TextPart,
)
from sift.backends.sql.connection import SqlConnection
from sift.exceptions import ConfigurationError
from sift.query import spelling
from sift.query.facets import CalendarInterval, HistogramFacet
from sift.query.nodes import (
    And,
    Autocomplete,
    Everything,
    FieldBoost,
    Match,
    Nearest,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    Similarity,
)
from sift.query.ranking import Boost
from sift.schema.fields import Field, VectorField
from sift.schema.index import Document

if TYPE_CHECKING:
    from sift.schema.index import Index

_WORD = re.compile(r"\w+")
# FTS rows of a document get rowids ``document id * _FIELDS + field position``,
# so a document's rows can be replaced by rowid range instead of a table scan.
_FIELDS = 64
# SQLite caps the number of parameters per statement.
_DELETE_BATCH = 500


def _distance_km(lat1: Any, lon1: Any, lat2: float, lon2: float) -> float | None:
    if lat1 is None or lon1 is None:
        return None
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def _floor_bucket(value: Any, interval: float) -> float | None:
    return None if value is None else math.floor(float(value) / interval) * interval


def _vector_score(similarity: str, stored: str | None, query: str) -> float | None:
    if stored is None:
        return None
    return vectors.score(Similarity(similarity), json.loads(stored), json.loads(query))


def _boost(value: Any, weight: float, half_life: float | None, kind: str) -> float:
    if value is None:
        return 0.0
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


def _path(name: str) -> str:
    # Quoted, so sub-field names like "author.name" are one key, not a path.
    return f'$."{name}"'


class TextCompiler(Compiler[TextPart]):
    """Text nodes as joined, scored FTS5 subqueries.

    Each text node becomes a subquery ``(doc_id, score)`` that the main query
    LEFT JOINs; boolean logic then works on whether a document has a row in
    each subquery, and the rank is the sum of their scores.
    """

    def __init__(
        self, backend: "SQLiteBackend", index: type["Index"], candidates: Condition
    ) -> None:
        self.backend = backend
        self.index = index
        self.candidates = candidates
        self.default_fields = index.searchable_fields()
        self.joins: list[sa.Subquery] = []

    def _subquery(
        self, node: Node, fields: tuple[FieldBoost, ...], expression: str
    ) -> TextPart:
        if not fields:
            return TextPart(sa.false(), sa.literal(0.0))
        fts = self.backend.fts
        boosts = sa.case(
            {boost.field: boost.boost for boost in fields}, value=fts.c.field, else_=0
        )
        # FTS5's rank column is BM25 (lower is better); unlike bm25() it may
        # be aggregated.
        subquery = (
            sa.select(fts.c.doc_id, sa.func.sum(-fts.c.rank * boosts).label("score"))
            .where(
                fts.c.content.op("MATCH", is_comparison=True)(expression),
                fts.c.index_name == self.index._meta.name,
                fts.c.field.in_([boost.field for boost in fields]),
            )
            .group_by(fts.c.doc_id)
            .subquery(f"t{len(self.joins)}")
        )
        self.joins.append(subquery)
        return TextPart(
            subquery.c.doc_id.is_not(None),
            sa.func.coalesce(subquery.c.score, 0),
            lambda name: self._highlight(name, expression),
        )

    def _highlight(self, name: str, expression: str) -> Expr:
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

    @handles(Match)
    def match(self, node: Match) -> TextPart:
        words = _WORD.findall(node.text)
        if not words:
            return TextPart(sa.false(), sa.literal(0.0))
        operator = " AND " if node.operator is Operator.AND else " OR "
        expression = operator.join(f'"{word}"' for word in words)
        return self._subquery(node, node.fields or self.default_fields, expression)

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> TextPart:
        words = _WORD.findall(node.text)
        if not words:
            return TextPart(sa.false(), sa.literal(0.0))
        terms = [f'"{word}"' for word in words[:-1]] + [f'"{words[-1]}"*']
        return self._subquery(
            node, node.fields or self.default_fields, " AND ".join(terms)
        )

    @handles(Phrase)
    def phrase(self, node: Phrase) -> TextPart:
        words = _WORD.findall(node.text)
        if not words:
            return TextPart(sa.false(), sa.literal(0.0))
        return self._subquery(
            node, node.fields or self.default_fields, '"' + " ".join(words) + '"'
        )

    @handles(Everything)
    def everything(self, node: Everything) -> TextPart:
        return TextPart(sa.true(), sa.literal(0.0))

    @handles(Pinned)
    def pinned(self, node: Pinned) -> TextPart:
        """Pinned documents match regardless, and outrank everything in their order."""
        organic = self.compile(node.query)
        if not node.ids:
            return organic
        doc_id = self.backend.table.c.doc_id
        rank = sa.case(
            {doc: PINNED_SCORE - position for position, doc in enumerate(node.ids)},
            value=doc_id,
            else_=organic.rank,
        )
        return TextPart(
            sa.or_(organic.condition, doc_id.in_(node.ids)), rank, organic.highlight
        )

    @handles(Nearest)
    def nearest(self, node: Nearest) -> TextPart:
        """The k closest among the filtered documents, scored in Python.

        A full scan: fine for the data sizes SQLite search is used for.
        """
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        table = self.backend.table
        stored = sa.func.json_extract(table.c.data, _path(node.field))
        score = sa.func.sift_vector_score(
            declared.similarity.value, stored, json.dumps(node.vector)
        )
        closest = (
            sa.select(table.c.doc_id)
            .where(self.candidates, stored.is_not(None))
            .order_by(score.desc())
            .limit(node.k)
        )
        return TextPart(table.c.doc_id.in_(closest), score)

    @handles(And)
    def and_(self, node: And) -> TextPart:
        return self._combine(node.children, sa.and_)

    @handles(Or)
    def or_(self, node: Or) -> TextPart:
        return self._combine(node.children, sa.or_)

    @handles(Not)
    def not_(self, node: Not) -> TextPart:
        inner = self.compile(node.child)
        return TextPart(sa.not_(inner.condition), sa.literal(0.0))

    def _combine(self, children: tuple[Node, ...], logic: Any) -> TextPart:
        parts = [self.compile(child) for child in children]
        highlighters = [part.highlight for part in parts if part.highlight is not None]
        return TextPart(
            logic(*(part.condition for part in parts)),
            sum((part.rank for part in parts), start=sa.literal(0.0)),
            highlighters[0] if highlighters else None,
        )


class SQLiteBackend(SqlBackend):
    family = "sqlite"
    dialect_name = "sqlite"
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
                Feature.COLLAPSE,
                Feature.SUGGEST,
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
        self.tokenize: str = self.options.get(
            "tokenize", "unicode61 remove_diacritics 2"
        )
        if "'" in self.tokenize:
            raise ConfigurationError("The FTS5 tokenize option can't contain quotes.")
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

    def scalar(self, name: str) -> Expr:
        return sa.func.json_extract(self.table.c.data, _path(name))

    def list_values(self, name: str) -> Any:
        return sa.func.json_each(self.table.c.data, _path(name)).table_valued("value")

    def element_values(self, name: str) -> Any:
        return sa.func.json_each(self.table.c.data, _path(name)).table_valued("value")

    def element_value(self, element: Expr, attr: str) -> Expr:
        return sa.func.json_extract(element, _path(attr))

    def cast(self, expr: Expr, declared: Field[Any]) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(expr, sa.Float())
        return expr

    def value(self, declared: Field[Any], value: Any) -> Expr:
        encoded = declared.to_json(value)
        if declared.type_name in NUMERIC:
            return sa.cast(sa.literal(str(encoded), sa.Text()), sa.Float())
        if declared.type_name == "boolean":
            return sa.literal(1 if encoded else 0, sa.Integer())
        return sa.literal(
            encoded if isinstance(encoded, str) else str(encoded), sa.Text()
        )

    def bind(self, declared: Field[Any], value: Any) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(sa.literal(str(value), sa.Text()), sa.Float())
        if declared.type_name == "boolean":
            return sa.literal(value, sa.Boolean())
        return sa.literal(value, sa.Text())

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

    def boost_factor(self, index: type["Index"], boost: Boost) -> Expr:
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
        with self.connection.atomic():
            self.run(CreateTable(self.table, if_not_exists=True))
            try:
                # FTS5 tables have no SQLAlchemy construct.
                self.run(
                    sa.text(
                        f'CREATE VIRTUAL TABLE IF NOT EXISTS "{self.fts_name}" USING '
                        "fts5(index_name UNINDEXED, doc_id UNINDEXED, field UNINDEXED, "
                        f"content, tokenize = '{self.tokenize}')"
                    )
                )
                # Every indexed word, for spelling suggestions.
                self.run(
                    sa.text(
                        f'CREATE VIRTUAL TABLE IF NOT EXISTS "{self.fts_name}_vocab" '
                        f"USING fts5vocab(\"{self.fts_name}\", 'instance')"
                    )
                )
            except Exception as exc:
                if "fts5" in str(exc).lower():
                    raise ConfigurationError(
                        "This SQLite build has no FTS5, which the SQLite search "
                        "backend needs. Use a Python/SQLite build with FTS5 enabled."
                    ) from exc
                raise

    @staticmethod
    def _text(value: Any) -> str:
        if isinstance(value, list | tuple):
            return "\n".join(str(item) for item in value if item is not None)
        return "" if value is None else str(value)

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        searchable = [boost.field for boost in index.searchable_fields()]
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
                self.connection.executemany(
                    text_rows,
                    [
                        {
                            "rowid": row_id * _FIELDS + position,
                            "index_name": name,
                            "doc_id": doc.id,
                            "field": field_name,
                            "content": text,
                        }
                        for position, field_name in enumerate(searchable)
                        if (text := self._text(doc.data.get(field_name)))
                    ],
                )
        return len(docs)

    def _delete_text(self, row_ids: list[int]) -> None:
        fts = self.fts
        for row_id in row_ids:
            self.run(
                sa.delete(fts).where(
                    fts.c.rowid.between(
                        row_id * _FIELDS, row_id * _FIELDS + _FIELDS - 1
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
        if declared.type_name == "integer" and float(facet.interval).is_integer():
            return int(value)
        return (
            declared.decode(value) if declared.type_name == "decimal" else float(value)
        )
