"""SQLite full-text search with FTS5, on tables shared by every index.

A documents table holds each prepared document as JSON; an FTS5 table holds
one row per searchable field of each document, so text can be matched per
field and ranked with BM25 times that field's boost. Filters, facets and
sorting read the JSON with SQLite's JSON functions.

The backend creates its tables itself in ``setup()``, so indexes never need
migrations. Geo distance and histogram bucketing use small Python functions
registered on the connection, so no optional SQLite math build is needed.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"database": "default"},
        },
    }
"""

import datetime as dt
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import batched
from typing import TYPE_CHECKING, Any

from django.db import OperationalError, connections, transaction

from asgiref.sync import sync_to_async

from django_sift.backends.sql import (
    FALSE,
    TRUE,
    SortKey,
    Sql,
    StagedRebuild,
    after_clause,
    cursor_values,
    join,
    order_clause,
)
from django_sift.core.backends import highlight, vectors
from django_sift.core.backends.base import (
    BaseBackend,
    Issue,
    Level,
    Rebuild,
    WriteResult,
)
from django_sift.core.backends.compiler import Compiler, handles
from django_sift.core.backends.features import Feature, Features
from django_sift.core.exceptions import ConfigurationError
from django_sift.core.fields import Field, ListField, VectorField
from django_sift.core.index import Document
from django_sift.core.query.facets import (
    Bucket,
    CalendarInterval,
    Facet,
    FacetResult,
    HistogramFacet,
    TermsFacet,
)
from django_sift.core.query.nodes import (
    And,
    AnyOf,
    Autocomplete,
    Compare,
    Comparison,
    DocumentIds,
    Exists,
    FieldBoost,
    GeoDistance,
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
)
from django_sift.core.query.sorting import SCORE
from django_sift.core.results import FacetResults, Hit, Results

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper

    from django_sift.core.index import Index
    from django_sift.core.query.search import SearchSpec

_WORD = re.compile(r"\w+")
_NUMERIC = {"integer", "float", "decimal"}
PINNED_SCORE = 1e9
_OPERATORS = {
    Comparison.EQ: "=",
    Comparison.NE: "<>",
    Comparison.GT: ">",
    Comparison.GTE: ">=",
    Comparison.LT: "<",
    Comparison.LTE: "<=",
}
# FTS rows of a document get rowids ``document id * _FIELDS + field position``,
# so a document's rows can be replaced by rowid range instead of a table scan.
_FIELDS = 64
_DELETE_BATCH = 500
_DATE_BUCKETS = {
    CalendarInterval.DAY: ("date(v)", ()),
    CalendarInterval.WEEK: ("date(v, 'weekday 0', '-6 days')", ()),
    CalendarInterval.MONTH: ("strftime(%s, v)", ("%Y-%m-01",)),
    CalendarInterval.YEAR: ("strftime(%s, v)", ("%Y-01-01",)),
}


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


def _path(name: str) -> str:
    return f"$.{name}"


def _json(name: str) -> Sql:
    return Sql("json_extract(data, %s)", (_path(name),))


def _cast(expr: Sql, field: Field[Any]) -> Sql:
    if field.type_name in _NUMERIC:
        return Sql(f"CAST({expr.text} AS REAL)", expr.params)
    return expr


def _value(field: Field[Any], value: Any) -> Sql:
    encoded = field.to_json(value)
    if field.type_name in _NUMERIC:
        return Sql("CAST(%s AS REAL)", (str(encoded),))
    if field.type_name == "boolean":
        return Sql("%s", (1 if encoded else 0,))
    return Sql("%s", (encoded if isinstance(encoded, str) else str(encoded),))


def _binder(field: Field[Any]) -> Callable[[Any], Sql]:
    """How a cursor value is bound to compare against ``field``'s sort expression."""
    if field.type_name in _NUMERIC:
        return lambda value: Sql("CAST(%s AS REAL)", (str(value),))
    if field.type_name == "boolean":
        return lambda value: Sql("%s", (value,))
    return lambda value: Sql("%s", (value,))


class FilterCompiler(Compiler[Sql]):
    """Compiles filter nodes to WHERE fragments over the JSON ``data`` column."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _on_values(self, name: str, condition: Callable[[Sql, Field[Any]], Sql]) -> Sql:
        """Apply ``condition`` to a field's value, or to any element of a list."""
        field = self.index.get_field(name)
        if isinstance(field, ListField):
            inner = condition(Sql("e.value"), field.inner)
            return Sql(
                f"EXISTS (SELECT 1 FROM json_each(data, %s) AS e WHERE {inner.text})",
                (_path(name), *inner.params),
            )
        return condition(_json(name), field)

    @handles(And)
    def and_(self, node: And) -> Sql:
        return join([self.compile(child) for child in node.children], " AND ")

    @handles(Or)
    def or_(self, node: Or) -> Sql:
        return join([self.compile(child) for child in node.children], " OR ")

    @handles(Not)
    def not_(self, node: Not) -> Sql:
        inner = self.compile(node.child)
        return Sql(f"NOT ({inner.text})", inner.params)

    @handles(Compare)
    def compare(self, node: Compare) -> Sql:
        if node.op is Comparison.NE:
            # Missing values count as "not equal", as in the search engines.
            equal = self.compare(Compare(node.field, Comparison.EQ, node.value))
            return Sql(f"NOT coalesce(({equal.text}), 0)", equal.params)
        operator = _OPERATORS[node.op]

        def condition(expr: Sql, element: Field[Any]) -> Sql:
            left, right = _cast(expr, element), _value(element, node.value)
            return Sql(
                f"{left.text} {operator} {right.text}", left.params + right.params
            )

        return self._on_values(node.field, condition)

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Sql:
        if not node.values:
            return FALSE
        return join(
            [self.compare(Compare(node.field, Comparison.EQ, v)) for v in node.values],
            " OR ",
        )

    @handles(Range)
    def range(self, node: Range) -> Sql:
        bounds = [
            Compare(node.field, op, value)
            for op, value in ((Comparison.GTE, node.gte), (Comparison.LTE, node.lte))
            if value is not None
        ]
        return (
            join([self.compare(bound) for bound in bounds], " AND ") if bounds else TRUE
        )

    @handles(Exists)
    def exists(self, node: Exists) -> Sql:
        if isinstance(self.index.get_field(node.field), ListField):
            return Sql(
                "coalesce(json_array_length(data, %s), 0) > 0", (_path(node.field),)
            )
        return Sql(
            "coalesce(json_type(data, %s), 'null') <> 'null'", (_path(node.field),)
        )

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Sql:
        # substr() rather than LIKE: LIKE ignores ASCII case in SQLite.
        return self._on_values(
            node.field,
            lambda expr, _: Sql(
                f"substr({expr.text}, 1, %s) = %s",
                (*expr.params, len(node.value), node.value),
            ),
        )

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Sql:
        return Sql(
            "sift_distance_km(json_extract(data, %s), json_extract(data, %s), %s, %s) <= %s",
            (
                f"{_path(node.field)}.lat",
                f"{_path(node.field)}.lon",
                node.lat,
                node.lon,
                node.km,
            ),
        )

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Sql:
        if not node.ids:
            return FALSE
        placeholders = ", ".join("%s" for _ in node.ids)
        return Sql(f"d.doc_id IN ({placeholders})", node.ids)

    @handles(TextNode)
    def text(self, node: TextNode) -> Sql:
        raise TypeError("Text queries belong in search(), not filter().")


def _vector_score(similarity: str, stored: str | None, query: str) -> float | None:
    if stored is None:
        return None
    return vectors.score(Similarity(similarity), json.loads(stored), json.loads(query))


@dataclass(frozen=True)
class TextSql:
    condition: Sql
    rank: Sql
    match: str | None
    """FTS5 expression of the positive terms, for highlighting."""


class TextCompiler(Compiler[TextSql]):
    """Compiles text nodes to joined, scored FTS5 subqueries.

    Each text node becomes a subquery ``(doc_id, score)`` that the main query
    LEFT JOINs as ``t<n>``; boolean logic then works on whether a document
    has a row in each subquery, and the rank is the sum of their scores.
    """

    def __init__(
        self,
        index: type["Index"],
        fts_table: str,
        default_fields: tuple[FieldBoost, ...],
        documents_table: str = "",
        candidates: Sql | None = None,
    ) -> None:
        self.index = index
        self.fts_table = fts_table
        self.default_fields = default_fields
        self.documents_table = documents_table
        self.candidates = candidates
        self.joins: list[Sql] = []

    @handles(Nearest)
    def nearest(self, node: Nearest) -> TextSql:
        """The k closest among the filtered documents, scored in Python.

        A full scan: fine for the data sizes SQLite search is used for.
        """
        assert self.candidates is not None
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        score = Sql(
            "sift_vector_score(%s, json_extract(d.data, %s), %s)",
            (declared.similarity.value, f"$.{node.field}", json.dumps(node.vector)),
        )
        condition = Sql(
            f"d.doc_id IN (SELECT d.doc_id FROM {self.documents_table} AS d "
            f"WHERE {self.candidates.text} AND json_extract(d.data, %s) IS NOT NULL "
            f"ORDER BY {score.text} DESC LIMIT %s)",
            (*self.candidates.params, f"$.{node.field}", *score.params, node.k),
        )
        return TextSql(condition, score, None)

    def _subquery(self, node: TextNode, expression: str) -> TextSql:
        fields = node.fields or self.default_fields
        if not fields:
            return TextSql(FALSE, Sql("0"), None)
        alias = f"t{len(self.joins)}"
        boosts = " ".join("WHEN %s THEN %s" for _ in fields)
        names = ", ".join("%s" for _ in fields)
        table = self.fts_table
        self.joins.append(
            Sql(
                # FTS5's rank column is BM25 (lower is better); unlike bm25()
                # it may be aggregated.
                f"LEFT JOIN (SELECT doc_id, sum(-rank * CASE field {boosts} ELSE 0 END) "
                f"AS score FROM {table} WHERE {table} MATCH %s AND index_name = %s "
                f"AND field IN ({names}) GROUP BY doc_id) AS {alias} "
                f"ON {alias}.doc_id = d.doc_id",
                (
                    *(
                        value
                        for boost in fields
                        for value in (boost.field, boost.boost)
                    ),
                    expression,
                    self.index._meta.name,
                    *(boost.field for boost in fields),
                ),
            )
        )
        return TextSql(
            Sql(f"{alias}.doc_id IS NOT NULL"),
            Sql(f"coalesce({alias}.score, 0)"),
            expression,
        )

    @handles(Match)
    def match(self, node: Match) -> TextSql:
        words = _WORD.findall(node.text)
        if not words:
            return TextSql(FALSE, Sql("0"), None)
        operator = " AND " if node.operator is Operator.AND else " OR "
        return self._subquery(node, operator.join(f'"{word}"' for word in words))

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> TextSql:
        words = _WORD.findall(node.text)
        if not words:
            return TextSql(FALSE, Sql("0"), None)
        terms = [f'"{word}"' for word in words[:-1]] + [f'"{words[-1]}"*']
        return self._subquery(node, " AND ".join(terms))

    @handles(Pinned)
    def pinned(self, node: Pinned) -> TextSql:
        """Pinned documents match regardless, and outrank everything in their order."""
        organic = self.compile(node.query)
        if not node.ids:
            return organic
        placeholders = ", ".join("%s" for _ in node.ids)
        condition = Sql(
            f"({organic.condition.text}) OR d.doc_id IN ({placeholders})",
            (*organic.condition.params, *node.ids),
        )
        cases = " ".join("WHEN %s THEN %s" for _ in node.ids)
        rank = Sql(
            f"CASE d.doc_id {cases} ELSE ({organic.rank.text}) END",
            (
                *(
                    value
                    for position, doc_id in enumerate(node.ids)
                    for value in (doc_id, PINNED_SCORE - position)
                ),
                *organic.rank.params,
            ),
        )
        return TextSql(condition, rank, organic.match)

    @handles(Phrase)
    def phrase(self, node: Phrase) -> TextSql:
        words = _WORD.findall(node.text)
        if not words:
            return TextSql(FALSE, Sql("0"), None)
        return self._subquery(node, '"' + " ".join(words) + '"')

    @handles(And)
    def and_(self, node: And) -> TextSql:
        return self._combine(node.children, " AND ")

    @handles(Or)
    def or_(self, node: Or) -> TextSql:
        return self._combine(node.children, " OR ")

    @handles(Not)
    def not_(self, node: Not) -> TextSql:
        inner = self.compile(node.child)
        return TextSql(
            Sql(f"NOT ({inner.condition.text})", inner.condition.params), Sql("0"), None
        )

    def _combine(self, children: tuple[Node, ...], logic: str) -> TextSql:
        parts = [self.compile(child) for child in children]
        matches = [f"({part.match})" for part in parts if part.match is not None]
        return TextSql(
            join([part.condition for part in parts], logic),
            join([part.rank for part in parts], " + "),
            " OR ".join(matches) or None,
        )


@dataclass
class SQLiteRequest:
    """The query before it runs; ``Search.native()`` hooks receive and may edit it."""

    joins: list[Sql]
    where: list[Sql]
    order_by: list[Sql]
    score: Sql
    limit: int
    offset: int
    extra: dict[str, Any] = field(default_factory=dict)


class SQLiteBackend(BaseBackend):
    family = "sqlite"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.CURSOR_PAGINATION,
                Feature.VECTOR_SEARCH,
            }
        )
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.database: str = self.options.get("database", "default")
        self.table: str = self.options.get("table", "sift_documents")
        self.tokenize: str = self.options.get(
            "tokenize", "unicode61 remove_diacritics 2"
        )

    @property
    def connection(self) -> "BaseDatabaseWrapper":
        return connections[self.database]

    def _quote(self, name: str) -> str:
        return self.connection.ops.quote_name(name)

    @property
    def documents_table(self) -> str:
        return self._quote(self.table)

    @property
    def fts_table(self) -> str:
        return self._quote(f"{self.table}_fts")

    def _cursor(self) -> Any:
        self.connection.ensure_connection()
        raw = self.connection.connection
        raw.create_function("sift_distance_km", 4, _distance_km, deterministic=True)
        raw.create_function("sift_floor_bucket", 2, _floor_bucket, deterministic=True)
        raw.create_function("sift_vector_score", 3, _vector_score, deterministic=True)
        return self.connection.cursor()

    def check(self) -> list[Issue]:
        vendor = self.connection.vendor
        if vendor != "sqlite":
            return [
                Issue(
                    Level.ERROR,
                    f"Database {self.database!r} is {vendor}, not SQLite.",
                    hint="Point OPTIONS['database'] at a SQLite database.",
                    id="django_sift.E020",
                )
            ]
        return []

    def setup(self, index: type["Index"]) -> None:
        with self._cursor() as cursor:
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {self.documents_table} ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, index_name TEXT NOT NULL, "
                "doc_id TEXT NOT NULL, data TEXT NOT NULL, UNIQUE (index_name, doc_id))"
            )
            try:
                cursor.execute(
                    f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.fts_table} USING fts5("
                    "index_name UNINDEXED, doc_id UNINDEXED, field UNINDEXED, content, "
                    f"tokenize = '{self.tokenize}')"
                )
            except OperationalError as exc:
                if "fts5" in str(exc).lower():
                    raise ConfigurationError(
                        "This SQLite build has no FTS5, which the SQLite search "
                        "backend needs. Use a Python/SQLite build with FTS5 enabled."
                    ) from exc
                raise

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return WriteResult(self.alias, self.write(index._meta.name, index, docs))

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        """Upsert ``docs`` under storage name ``name`` (an index or its staging)."""
        searchable = [boost.field for boost in index.searchable_fields()]
        if len(searchable) > _FIELDS:
            raise ConfigurationError(
                f"{index._meta.name} has more than {_FIELDS} searchable fields."
            )
        with transaction.atomic(using=self.database), self._cursor() as cursor:
            for doc in docs:
                cursor.execute(
                    f"INSERT INTO {self.documents_table} (index_name, doc_id, data) "
                    "VALUES (%s, %s, %s) ON CONFLICT (index_name, doc_id) "
                    "DO UPDATE SET data = excluded.data RETURNING id",
                    (name, doc.id, json.dumps(index.to_json(doc.data))),
                )
                row_id = cursor.fetchone()[0]
                self._delete_text(cursor, [row_id])
                cursor.executemany(
                    f"INSERT INTO {self.fts_table} "
                    "(rowid, index_name, doc_id, field, content) VALUES (%s, %s, %s, %s, %s)",
                    [
                        (row_id * _FIELDS + position, name, doc.id, field_name, text)
                        for position, field_name in enumerate(searchable)
                        if (text := self._text(doc.data.get(field_name)))
                    ],
                )
        return len(docs)

    @staticmethod
    def _text(value: Any) -> str:
        if isinstance(value, list | tuple):
            return "\n".join(str(item) for item in value if item is not None)
        return "" if value is None else str(value)

    def _delete_text(self, cursor: Any, row_ids: list[int]) -> None:
        for row_id in row_ids:
            cursor.execute(
                f"DELETE FROM {self.fts_table} WHERE rowid BETWEEN %s AND %s",
                (row_id * _FIELDS, row_id * _FIELDS + _FIELDS - 1),
            )

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        removed = 0
        with transaction.atomic(using=self.database), self._cursor() as cursor:
            # Chunked: SQLite caps the number of parameters per statement.
            for chunk in batched(ids, _DELETE_BATCH):
                placeholders = ", ".join("%s" for _ in chunk)
                cursor.execute(
                    f"SELECT id FROM {self.documents_table} "
                    f"WHERE index_name = %s AND doc_id IN ({placeholders})",
                    (index._meta.name, *chunk),
                )
                row_ids = [row[0] for row in cursor.fetchall()]
                self._delete_text(cursor, row_ids)
                cursor.execute(
                    f"DELETE FROM {self.documents_table} "
                    f"WHERE index_name = %s AND doc_id IN ({placeholders})",
                    (index._meta.name, *chunk),
                )
                removed += len(row_ids)
        return WriteResult(self.alias, removed)

    def _clear(self, index: type["Index"]) -> WriteResult:
        return WriteResult(self.alias, self.remove_all(index._meta.name))

    def remove_all(self, name: str) -> int:
        with transaction.atomic(using=self.database), self._cursor() as cursor:
            cursor.execute(
                f"DELETE FROM {self.fts_table} WHERE index_name = %s", (name,)
            )
            cursor.execute(
                f"DELETE FROM {self.documents_table} WHERE index_name = %s", (name,)
            )
            return cursor.rowcount

    def replace(self, name: str, staging: str) -> None:
        with transaction.atomic(using=self.database), self._cursor() as cursor:
            for table in (self.fts_table, self.documents_table):
                cursor.execute(f"DELETE FROM {table} WHERE index_name = %s", (name,))
                cursor.execute(
                    f"UPDATE {table} SET index_name = %s WHERE index_name = %s",
                    (name, staging),
                )

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return StagedRebuild(self, index)

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await sync_to_async(self._execute, thread_sensitive=True)(index, spec)

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        filters = FilterCompiler(index)
        scope = [
            Sql("d.index_name = %s", (index._meta.name,)),
            *(filters.compile(node) for node in spec.filters),
        ]
        text_compiler = TextCompiler(
            index,
            self.fts_table,
            index.searchable_fields(),
            self.documents_table,
            join(scope, " AND "),
        )
        text = text_compiler.compile(spec.query) if spec.query is not None else None
        base = [scope[0]]
        if text is not None:
            base.append(text.condition)
        base += scope[1:]
        selections = {
            facet.field: filters.compile(AnyOf(facet.field, facet.selected))
            for facet in spec.facets
            if isinstance(facet, TermsFacet) and facet.selected
        }

        keys = self._sort_keys(index, spec, text)
        if spec.after is not None:
            base.append(after_clause(keys, spec.after))
        request = SQLiteRequest(
            joins=text_compiler.joins,
            where=[*base, *selections.values()],
            order_by=order_clause(keys),
            score=text.rank if text is not None else Sql("NULL"),
            limit=spec.page_size,
            offset=0 if spec.after is not None else (spec.page - 1) * spec.page_size,
        )
        for hook in spec.native:
            request = hook(request) or request

        source = join(request.joins, " ", group=False)
        where = join(request.where, " AND ")
        headlines = [
            Sql(
                f"(SELECT highlight({self.fts_table}, 3, %s, %s) "
                f"FROM {self.fts_table} WHERE {self.fts_table} MATCH %s "
                "AND index_name = d.index_name AND doc_id = d.doc_id AND field = %s)",
                (highlight.START, highlight.END, text.match, name),
            )
            for name in spec.highlight
            if text is not None and text.match is not None
        ]
        columns = join(
            [request.score, *headlines, *(key.expr for key in keys)], ", ", group=False
        )
        order = join(request.order_by, ", ", group=False)
        from_clause = f"{self.documents_table} AS d {source.text}"

        with self._cursor() as cursor:
            cursor.execute(
                f"SELECT count(*) FROM {from_clause} WHERE {where.text}",
                (*source.params, *where.params),
            )
            total = cursor.fetchone()[0]
            cursor.execute(
                f"SELECT d.doc_id, d.data, {columns.text} FROM {from_clause} "
                f"WHERE {where.text} ORDER BY {order.text} LIMIT %s OFFSET %s",
                (
                    *columns.params,
                    *source.params,
                    *where.params,
                    *order.params,
                    request.limit,
                    request.offset,
                ),
            )
            rows = cursor.fetchall()
            facets = {
                facet.field: self._facet(cursor, index, facet, source, base, selections)
                for facet in spec.facets
            }

        hits = []
        for doc_id, data, score, *rest in rows:
            marked, key_values = rest[: len(headlines)], rest[len(headlines) :]
            highlights = {
                name: (highlight.render(fragment),)
                for name, fragment in zip(spec.highlight, marked, strict=False)
                if highlight.has_match(fragment)
            }
            hits.append(
                Hit(
                    id=doc_id,
                    doc=index.from_document(
                        Document(doc_id, index.from_json(json.loads(data)))
                    ),
                    score=float(score) if score is not None else None,
                    highlights=highlights,
                    sort_key=cursor_values(key_values),
                )
            )
        return Results(
            index=index,
            spec=spec,
            hits=tuple(hits),
            total=total,
            facets=FacetResults(facets),
            raw=request,
        )

    def _sort_keys(
        self, index: type["Index"], spec: "SearchSpec", text: TextSql | None
    ) -> list[SortKey]:
        """The ORDER BY keys, always ending in the document id so the order is total."""
        keys: list[SortKey] = []
        sorts = [(sort.field, sort.descending) for sort in spec.sort] or (
            [(SCORE, True)] if text is not None else []
        )
        for name, descending in sorts:
            if name == SCORE:
                score = text.rank if text is not None else Sql("NULL")
                keys.append(SortKey(score, descending, lambda v: Sql("%s", (v,))))
                continue
            field = index.get_field(name)
            keys.append(SortKey(_cast(_json(name), field), descending, _binder(field)))
        keys.append(SortKey(Sql("d.doc_id"), False, lambda v: Sql("%s", (str(v),))))
        return keys

    def _facet(
        self,
        cursor: Any,
        index: type["Index"],
        facet: Facet,
        source: Sql,
        base: list[Sql],
        selections: dict[str, Sql],
    ) -> FacetResult:
        field = index.get_field(facet.field)
        element = field.inner if isinstance(field, ListField) else field
        own_excluded = isinstance(facet, TermsFacet) and facet.multi
        where = join(
            [
                *base,
                *(
                    selection
                    for name, selection in selections.items()
                    if not (own_excluded and name == facet.field)
                ),
            ],
            " AND ",
        )
        from_clause = f"{self.documents_table} AS d {source.text}"
        if isinstance(field, ListField):
            values = Sql(
                f"SELECT d.doc_id, e.value AS v FROM {from_clause}, "
                f"json_each(d.data, %s) AS e WHERE {where.text}",
                (*source.params, _path(facet.field), *where.params),
            )
        else:
            values = Sql(
                f"SELECT d.doc_id, json_extract(d.data, %s) AS v FROM {from_clause} "
                f"WHERE {where.text}",
                (_path(facet.field), *source.params, *where.params),
            )

        if isinstance(facet, HistogramFacet):
            return FacetResult(
                facet.field, self._histogram(cursor, element, facet, values)
            )

        assert isinstance(facet, TermsFacet)

        def terms(extra: str) -> str:
            return (
                f"SELECT v, count(DISTINCT doc_id) AS n FROM ({values.text}) "
                f"WHERE v IS NOT NULL {extra} GROUP BY v ORDER BY n DESC, v"
            )

        cursor.execute(terms("") + " LIMIT %s", (*values.params, facet.size))
        counts = {element.from_json(value): count for value, count in cursor.fetchall()}
        missing = [value for value in facet.selected if value not in counts]
        if missing:
            placeholders = ", ".join("%s" for _ in missing)
            cursor.execute(
                terms(f"AND v IN ({placeholders})"),
                (*values.params, *(element.to_json(value) for value in missing)),
            )
            found = {
                element.from_json(value): count for value, count in cursor.fetchall()
            }
            counts.update({value: found.get(value, 0) for value in missing})
        selected = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(value, count, value in selected)
                for value, count in counts.items()
            ),
        )

    def _histogram(
        self, cursor: Any, element: Field[Any], facet: HistogramFacet, values: Sql
    ) -> tuple[Bucket, ...]:
        if isinstance(facet.interval, CalendarInterval):
            expression, params = _DATE_BUCKETS[facet.interval]
            bucket = Sql(expression, params)
        else:
            bucket = Sql("sift_floor_bucket(v, %s)", (facet.interval,))
        cursor.execute(
            f"SELECT {bucket.text} AS b, count(DISTINCT doc_id) FROM ({values.text}) "
            "WHERE v IS NOT NULL GROUP BY b ORDER BY b",
            (*bucket.params, *values.params),
        )
        return tuple(
            Bucket(self._bucket_value(element, facet, value), count)
            for value, count in cursor.fetchall()
        )

    @staticmethod
    def _bucket_value(element: Field[Any], facet: HistogramFacet, value: Any) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return dt.date.fromisoformat(value)
        if element.type_name == "integer" and float(facet.interval).is_integer():
            return int(value)
        return element.decode(value) if element.type_name == "decimal" else float(value)
