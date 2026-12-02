"""PostgreSQL full-text search on one table shared by every index.

Each row holds a prepared document as JSONB plus a ``tsvector`` over its
searchable fields. Text matching uses a GIN index on the vector; equality
filters compile to JSONB containment so a GIN index on the data serves them;
other filters, facets and sorting cast the JSONB values per field type.

The backend creates its table itself in ``setup()`` (like a search engine
creates its index), so indexes never need migrations.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "django_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {"database": "default", "config": "english"},
        },
    }
"""

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.db import connections, transaction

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
from django_sift.core.backends import highlight
from django_sift.core.backends.base import (
    BaseBackend,
    Issue,
    Level,
    Rebuild,
    WriteResult,
)
from django_sift.core.backends.compiler import Compiler, handles
from django_sift.core.backends.features import Feature, Features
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
    Fuzzy,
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
_RANGED = _NUMERIC | {"date", "datetime"}
_OPERATORS = {
    Comparison.EQ: "=",
    Comparison.NE: "<>",
    Comparison.GT: ">",
    Comparison.GTE: ">=",
    Comparison.LT: "<",
    Comparison.LTE: "<=",
}
_HEADLINE_OPTIONS = (
    f"StartSel={highlight.START}, StopSel={highlight.END}, HighlightAll=true"
)


def _cast(expr: Sql, field: Field[Any]) -> Sql:
    if field.type_name in _NUMERIC:
        return Sql(f"({expr.text})::numeric", expr.params)
    if field.type_name == "boolean":
        return Sql(f"({expr.text})::boolean", expr.params)
    return expr


def _scalar(name: str) -> Sql:
    # Inlined rather than a parameter so the expression matches the
    # per-field expression indexes created in setup(). Field names are
    # Python identifiers, checked here because they enter the SQL text.
    if not name.isidentifier():
        raise ValueError(f"Invalid field name {name!r}.")
    return Sql(f"(data ->> '{name}')")


def _value(field: Field[Any], value: Any) -> Sql:
    encoded = field.to_json(value)
    if field.type_name in _NUMERIC:
        return Sql("%s::numeric", (str(encoded),))
    if field.type_name == "boolean":
        return Sql("%s::boolean", (encoded,))
    return Sql("%s", (encoded if isinstance(encoded, str) else str(encoded),))


def _like_prefix(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def _binder(field: Field[Any]) -> Callable[[Any], Sql]:
    """How a cursor value is bound to compare against ``field``'s sort expression."""
    if field.type_name in _NUMERIC:
        return lambda value: Sql("%s::numeric", (str(value),))
    if field.type_name == "boolean":
        return lambda value: Sql("%s::boolean", (value,))
    return lambda value: Sql("%s", (value,))


class FilterCompiler(Compiler[Sql]):
    """Compiles filter nodes to WHERE fragments over the ``data`` column."""

    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _on_values(self, name: str, condition: Callable[[Sql, Field[Any]], Sql]) -> Sql:
        """Apply ``condition`` to a field's value, or to any element of a list."""
        field = self.index.get_field(name)
        if isinstance(field, ListField):
            inner = condition(Sql("e.v"), field.inner)
            return Sql(
                "EXISTS (SELECT 1 FROM jsonb_array_elements_text(data -> %s) AS e(v) "
                f"WHERE {inner.text})",
                (name, *inner.params),
            )
        return condition(_scalar(name), field)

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
        field = self.index.get_field(node.field)
        element = field.inner if isinstance(field, ListField) else field
        if node.op is Comparison.EQ and element.type_name != "decimal":
            encoded = element.to_json(node.value)
            document = [encoded] if isinstance(field, ListField) else encoded
            return Sql("data @> %s::jsonb", (json.dumps({node.field: document}),))
        if node.op is Comparison.NE:
            # Missing values count as "not equal", as in the search engines.
            equal = self.compare(Compare(node.field, Comparison.EQ, node.value))
            return Sql(f"NOT coalesce(({equal.text}), false)", equal.params)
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
            [
                self.compare(Compare(node.field, Comparison.EQ, value))
                for value in node.values
            ],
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
        field = self.index.get_field(node.field)
        if isinstance(field, ListField):
            return Sql("jsonb_array_length(data -> %s) > 0", (node.field,))
        return Sql("jsonb_typeof(data -> %s) <> 'null'", (node.field,))

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Sql:
        return self._on_values(
            node.field,
            lambda expr, _: Sql(
                f"{expr.text} LIKE %s", (*expr.params, _like_prefix(node.value))
            ),
        )

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Sql:
        lat = "((data -> %s ->> 'lat')::float8)"
        lon = "((data -> %s ->> 'lon')::float8)"
        return Sql(
            "jsonb_typeof(data -> %s) = 'object' AND 6371.0 * 2 * asin(sqrt("
            f"power(sin(radians({lat} - %s) / 2), 2) + cos(radians(%s)) "
            f"* cos(radians({lat})) * power(sin(radians({lon} - %s) / 2), 2)"
            ")) <= %s",
            (
                node.field,
                node.field,
                node.lat,
                node.lat,
                node.field,
                node.field,
                node.lon,
                node.km,
            ),
        )

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Sql:
        if not node.ids:
            return FALSE
        placeholders = ", ".join("%s" for _ in node.ids)
        return Sql(f"doc_id IN ({placeholders})", node.ids)

    @handles(TextNode)
    def text(self, node: TextNode) -> Sql:
        raise TypeError("Text queries belong in search(), not filter().")


@dataclass(frozen=True)
class TextSql:
    condition: Sql
    rank: Sql
    tsquery: Sql | None
    """The positive terms, for highlighting; None under a negation."""


# pgvector operator and the score (higher is closer) it becomes.
_VECTOR_OPERATORS = {
    Similarity.COSINE: ("<=>", "1 - ({distance}) / 2"),
    Similarity.DOT_PRODUCT: ("<#>", "(1 - ({distance})) / 2"),
    Similarity.L2: ("<->", "1 / (1 + power({distance}, 2))"),
}
_VECTOR_OPCLASSES = {
    Similarity.COSINE: "vector_cosine_ops",
    Similarity.DOT_PRODUCT: "vector_ip_ops",
    Similarity.L2: "vector_l2_ops",
}


def vector_expression(name: str, declared: VectorField) -> Sql:
    # The field name is inlined (it's a declared, validated identifier) so
    # the expression matches the index definition exactly.
    if not re.fullmatch(r"\w+", name):
        raise ValueError(f"Unexpected field name {name!r}.")
    return Sql(f"((data -> '{name}')::text)::vector({declared.dims})")


class TextCompiler(Compiler[TextSql]):
    """Compiles text nodes to a match condition, a rank and a headline query."""

    def __init__(
        self,
        config: str,
        default_fields: tuple[FieldBoost, ...],
        index: type["Index"] | None = None,
        candidates: Sql | None = None,
        table: str = "",
    ) -> None:
        self.config = config
        self.default_fields = default_fields
        self.index = index
        self.candidates = candidates
        self.table = table

    @handles(Nearest)
    def nearest(self, node: Nearest) -> TextSql:
        """The k closest among the filtered documents, via pgvector.

        The vector is read from ``data`` with the same expression as the
        per-index HNSW index, so the planner can use it.
        """
        assert self.index is not None and self.candidates is not None
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        vector = vector_expression(node.field, declared)
        query = "[" + ",".join(repr(x) for x in node.vector) + "]"
        operator, score = _VECTOR_OPERATORS[declared.similarity]
        distance = Sql(
            f"({vector.text}) {operator} %s::vector", (*vector.params, query)
        )
        condition = Sql(
            f"doc_id IN (SELECT doc_id FROM {self.table} WHERE {self.candidates.text} "
            f"AND data ? %s ORDER BY {distance.text} LIMIT %s)",
            (*self.candidates.params, node.field, *distance.params, node.k),
        )
        rank = Sql(score.format(distance=distance.text), distance.params)
        return TextSql(condition, rank, None)

    def _text(self, node: TextNode, tsquery: Sql) -> TextSql:
        fields = node.fields or self.default_fields
        if node.fields:
            condition = join(
                [
                    Sql(
                        f"to_tsvector(%s::regconfig, coalesce(data ->> %s, '')) @@ {tsquery.text}",
                        (self.config, boost.field, *tsquery.params),
                    )
                    for boost in fields
                ],
                " OR ",
            )
        else:
            condition = Sql(f"search @@ {tsquery.text}", tsquery.params)
        rank = join(
            [
                Sql(
                    "%s * ts_rank(to_tsvector(%s::regconfig, coalesce(data ->> %s, '')), "
                    f"{tsquery.text})",
                    (boost.boost, self.config, boost.field, *tsquery.params),
                )
                for boost in fields
            ],
            " + ",
        )
        return TextSql(condition, rank if fields else Sql("0"), tsquery)

    @handles(Match)
    def match(self, node: Match) -> TextSql:
        words = _WORD.findall(node.text)
        if not words:
            return TextSql(FALSE, Sql("0"), None)
        if node.operator is Operator.AND:
            tsquery = Sql(
                "plainto_tsquery(%s::regconfig, %s)", (self.config, node.text)
            )
        else:
            tsquery = join(
                [
                    Sql("plainto_tsquery(%s::regconfig, %s)", (self.config, w))
                    for w in words
                ],
                " || ",
            )
            tsquery = Sql(f"({tsquery.text})", tsquery.params)
        return self._text(node, tsquery)

    @handles(Pinned)
    def pinned(self, node: Pinned) -> TextSql:
        """Pinned documents match regardless, and outrank everything in their order."""
        organic = self.compile(node.query)
        if not node.ids:
            return organic
        placeholders = ", ".join("%s" for _ in node.ids)
        condition = Sql(
            f"({organic.condition.text}) OR doc_id IN ({placeholders})",
            (*organic.condition.params, *node.ids),
        )
        cases = " ".join("WHEN %s THEN %s" for _ in node.ids)
        rank = Sql(
            f"CASE doc_id {cases} ELSE ({organic.rank.text}) END",
            (
                *(
                    value
                    for position, doc_id in enumerate(node.ids)
                    for value in (doc_id, PINNED_SCORE - position)
                ),
                *organic.rank.params,
            ),
        )
        return TextSql(condition, rank, organic.tsquery)

    @handles(Phrase)
    def phrase(self, node: Phrase) -> TextSql:
        return self._text(
            node, Sql("phraseto_tsquery(%s::regconfig, %s)", (self.config, node.text))
        )

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> TextSql:
        """All words as lexemes, the last as a prefix (``'vi':*``).

        Words come from ``\\w+``, so quoting them can't inject tsquery syntax.
        """
        words = _WORD.findall(node.text)
        if not words:
            return TextSql(FALSE, Sql("0"), None)
        terms = [f"'{word}'" for word in words[:-1]] + [f"'{words[-1]}':*"]
        tsquery = Sql("to_tsquery(%s::regconfig, %s)", (self.config, " & ".join(terms)))
        return self._text(node, tsquery)

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> TextSql:
        """Trigram word similarity (pg_trgm), so misspellings still match.

        Uses pg_trgm's ``word_similarity_threshold`` (0.6 by default);
        ``distance`` has no trigram equivalent and is ignored.
        """
        fields = node.fields or self.default_fields
        if not fields:
            return TextSql(FALSE, Sql("0"), None)
        # "%%" is a literal % in a parameterized query: "<%" is pg_trgm's
        # word-similarity operator.
        condition = join(
            [
                Sql("%s <%% coalesce(data ->> %s, '')", (node.text, boost.field))
                for boost in fields
            ],
            " OR ",
        )
        rank = join(
            [
                Sql(
                    "%s * word_similarity(%s, coalesce(data ->> %s, ''))",
                    (boost.boost, node.text, boost.field),
                )
                for boost in fields
            ],
            " + ",
        )
        return TextSql(condition, rank, None)

    @handles(And)
    def and_(self, node: And) -> TextSql:
        return self._combine(node.children, " AND ", " && ")

    @handles(Or)
    def or_(self, node: Or) -> TextSql:
        return self._combine(node.children, " OR ", " || ")

    @handles(Not)
    def not_(self, node: Not) -> TextSql:
        inner = self.compile(node.child)
        return TextSql(
            Sql(f"NOT ({inner.condition.text})", inner.condition.params), Sql("0"), None
        )

    def _combine(
        self, children: tuple[Node, ...], logic: str, tsquery_op: str
    ) -> TextSql:
        parts = [self.compile(child) for child in children]
        queries = [part.tsquery for part in parts if part.tsquery is not None]
        tsquery = join(queries, tsquery_op) if queries else None
        return TextSql(
            join([part.condition for part in parts], logic),
            join([part.rank for part in parts], " + "),
            Sql(f"({tsquery.text})", tsquery.params) if tsquery else None,
        )


@dataclass
class PostgresRequest:
    """The query before it runs; ``Search.native()`` hooks receive and may edit it."""

    where: list[Sql]
    order_by: list[Sql]
    score: Sql
    limit: int
    offset: int
    extra: dict[str, Any] = field(default_factory=dict)


class PostgresBackend(BaseBackend):
    family = "postgres"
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
            }
        )
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.database: str = self.options.get("database", "default")
        self.table: str = self.options.get("table", "sift_documents")
        self.config: str = self.options.get("config", "english")
        self.fuzzy: bool = self.options.get("fuzzy", False)
        self.vectors: bool = self.options.get("vectors", False)
        extra = {Feature.TEXT_FUZZY} if self.fuzzy else set()
        if self.vectors:
            extra.add(Feature.VECTOR_SEARCH)
        if extra:
            self.features = replace(
                type(self).features,
                supported=type(self).features.supported | extra,
            )

    @property
    def connection(self) -> "BaseDatabaseWrapper":
        return connections[self.database]

    @property
    def quoted_table(self) -> str:
        return self.connection.ops.quote_name(self.table)

    def check(self) -> list[Issue]:
        vendor = self.connection.vendor
        if vendor != "postgresql":
            return [
                Issue(
                    Level.ERROR,
                    f"Database {self.database!r} is {vendor}, not PostgreSQL.",
                    hint="Point OPTIONS['database'] at a PostgreSQL database.",
                    id="django_sift.E010",
                )
            ]
        return []

    def setup(self, index: type["Index"]) -> None:
        table, quote = self.quoted_table, self.connection.ops.quote_name
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {table} ("
                "index_name text NOT NULL, doc_id text NOT NULL, "
                "data jsonb NOT NULL, search tsvector NOT NULL, "
                "PRIMARY KEY (index_name, doc_id))"
            )
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {quote(self.table + '_search')} "
                f"ON {table} USING gin (search)"
            )
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS {quote(self.table + '_data')} "
                f"ON {table} USING gin (data jsonb_path_ops)"
            )
            if self.fuzzy:
                cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            if self.vectors:
                cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            for statement in self._field_indexes(index):
                cursor.execute(statement)

    def _field_indexes(self, index: type["Index"]) -> list[str]:
        """Partial expression indexes for range filters and sorting on one index.

        Equality is already served by the GIN index on ``data``; these cover
        ``<``/``>``/ranges and ORDER BY on sortable and numeric/date fields.
        """
        statements = []
        name = index._meta.name
        literal = name.replace("'", "''")
        for field_name, declared in index.get_fields().items():
            if isinstance(declared, VectorField):
                if self.vectors:
                    statements.append(self._vector_index(name, field_name, declared))
                continue
            ranged = declared.filterable and declared.type_name in _RANGED
            if isinstance(declared, ListField) or not (declared.sortable or ranged):
                continue
            digest = hashlib.sha1(f"{name}.{field_name}".encode()).hexdigest()[:12]
            expression = _cast(_scalar(field_name), declared).text
            statements.append(
                f"CREATE INDEX IF NOT EXISTS "
                f"{self.connection.ops.quote_name(f'{self.table}_{digest}')} "
                f"ON {self.quoted_table} (({expression})) WHERE index_name = '{literal}'"
            )
        return statements

    def _vector_index(self, name: str, field_name: str, declared: VectorField) -> str:
        """A partial HNSW index over one index's vectors in the shared table."""
        digest = hashlib.sha1(f"{name}.{field_name}".encode()).hexdigest()[:12]
        literal = name.replace("'", "''")
        expression = vector_expression(field_name, declared).text
        return (
            f"CREATE INDEX IF NOT EXISTS "
            f"{self.connection.ops.quote_name(f'{self.table}_{digest}')} "
            f"ON {self.quoted_table} USING hnsw (({expression}) "
            f"{_VECTOR_OPCLASSES[declared.similarity]}) "
            f"WHERE index_name = '{literal}' AND data ? '{field_name}'"
        )

    def _search_text(self, index: type["Index"], data: Mapping[str, Any]) -> str:
        values: list[str] = []
        for boost in index.searchable_fields():
            value = data.get(boost.field)
            if isinstance(value, list | tuple):
                values.extend(str(item) for item in value if item is not None)
            elif value is not None:
                values.append(str(value))
        return "\n".join(values)

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return WriteResult(self.alias, self.write(index._meta.name, index, docs))

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        """Upsert ``docs`` under storage name ``name`` (an index or its staging)."""
        rows = [
            (
                name,
                doc.id,
                json.dumps(index.to_json(doc.data)),
                self.config,
                self._search_text(index, doc.data),
            )
            for doc in docs
        ]
        with (
            transaction.atomic(using=self.database),
            self.connection.cursor() as cursor,
        ):
            cursor.executemany(
                f"INSERT INTO {self.quoted_table} (index_name, doc_id, data, search) "
                "VALUES (%s, %s, %s::jsonb, to_tsvector(%s::regconfig, %s)) "
                "ON CONFLICT (index_name, doc_id) DO UPDATE "
                "SET data = EXCLUDED.data, search = EXCLUDED.search",
                rows,
            )
        return len(rows)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"DELETE FROM {self.quoted_table} WHERE index_name = %s AND doc_id = ANY(%s)",
                (index._meta.name, ids),
            )
            return WriteResult(self.alias, cursor.rowcount)

    def _clear(self, index: type["Index"]) -> WriteResult:
        return WriteResult(self.alias, self.remove_all(index._meta.name))

    def remove_all(self, name: str) -> int:
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"DELETE FROM {self.quoted_table} WHERE index_name = %s", (name,)
            )
            return cursor.rowcount

    def replace(self, name: str, staging: str) -> None:
        with (
            transaction.atomic(using=self.database),
            self.connection.cursor() as cursor,
        ):
            cursor.execute(
                f"DELETE FROM {self.quoted_table} WHERE index_name = %s", (name,)
            )
            cursor.execute(
                f"UPDATE {self.quoted_table} SET index_name = %s WHERE index_name = %s",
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
            Sql("index_name = %s", (index._meta.name,)),
            *(filters.compile(node) for node in spec.filters),
        ]
        text = (
            TextCompiler(
                self.config,
                index.searchable_fields(),
                index,
                join(scope, " AND "),
                self.quoted_table,
            ).compile(spec.query)
            if spec.query is not None
            else None
        )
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
        request = PostgresRequest(
            where=[*base, *selections.values()],
            order_by=order_clause(keys),
            score=text.rank if text is not None else Sql("NULL::float8"),
            limit=spec.page_size,
            offset=0 if spec.after is not None else (spec.page - 1) * spec.page_size,
        )
        for hook in spec.native:
            request = hook(request) or request

        where = join(request.where, " AND ")
        table = self.quoted_table
        headlines = [
            Sql(
                "ts_headline(%s::regconfig, coalesce(data ->> %s, ''), "
                f"{text.tsquery.text}, %s)",
                (self.config, name, *text.tsquery.params, _HEADLINE_OPTIONS),
            )
            for name in spec.highlight
            if text is not None and text.tsquery is not None
        ]
        columns = join(
            [request.score, *headlines, *(key.expr for key in keys)], ", ", group=False
        )
        order = join(request.order_by, ", ", group=False)

        with self.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT count(*) FROM {table} WHERE {where.text}", where.params
            )
            total = cursor.fetchone()[0]
            cursor.execute(
                f"SELECT doc_id, data, {columns.text} FROM {table} "
                f"WHERE {where.text} ORDER BY {order.text} LIMIT %s OFFSET %s",
                (
                    *columns.params,
                    *where.params,
                    *order.params,
                    request.limit,
                    request.offset,
                ),
            )
            rows = cursor.fetchall()
            facets = {
                facet.field: self._facet(cursor, index, facet, base, selections)
                for facet in spec.facets
            }

        hits = []
        for doc_id, data, score, *rest in rows:
            marked, key_values = rest[: len(headlines)], rest[len(headlines) :]
            # Django has psycopg hand JSONB back as text.
            data = json.loads(data) if isinstance(data, str) else data
            highlights = {
                name: (highlight.render(fragment),)
                for name, fragment in zip(spec.highlight, marked, strict=False)
                if highlight.has_match(fragment)
            }
            hits.append(
                Hit(
                    id=doc_id,
                    doc=index.from_document(Document(doc_id, index.from_json(data))),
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
                score = text.rank if text is not None else Sql("NULL::float8")
                keys.append(
                    SortKey(score, descending, lambda v: Sql("%s::float8", (v,)))
                )
                continue
            field = index.get_field(name)
            keys.append(
                SortKey(_cast(_scalar(name), field), descending, _binder(field))
            )
        keys.append(SortKey(Sql("doc_id"), False, lambda v: Sql("%s", (str(v),))))
        return keys

    def _facet(
        self,
        cursor: Any,
        index: type["Index"],
        facet: Facet,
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
        if isinstance(field, ListField):
            source = Sql(
                f"SELECT doc_id, e.v FROM {self.quoted_table} "
                "CROSS JOIN LATERAL jsonb_array_elements_text(data -> %s) AS e(v) "
                f"WHERE {where.text}",
                (facet.field, *where.params),
            )
        else:
            source = Sql(
                f"SELECT doc_id, data ->> %s AS v FROM {self.quoted_table} WHERE {where.text}",
                (facet.field, *where.params),
            )

        if isinstance(facet, HistogramFacet):
            return FacetResult(
                facet.field, self._histogram(cursor, element, facet, source)
            )

        assert isinstance(facet, TermsFacet)

        def terms(extra: str) -> str:
            return (
                f"SELECT v, count(DISTINCT doc_id) AS n FROM ({source.text}) AS s "
                f"WHERE v IS NOT NULL {extra} GROUP BY v ORDER BY n DESC, v"
            )

        cursor.execute(terms("") + " LIMIT %s", (*source.params, facet.size))
        counts = {element.from_json(value): count for value, count in cursor.fetchall()}
        missing = [value for value in facet.selected if value not in counts]
        if missing:
            cursor.execute(
                terms("AND v = ANY(%s)"),
                (*source.params, [str(element.to_json(value)) for value in missing]),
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
        self, cursor: Any, element: Field[Any], facet: HistogramFacet, source: Sql
    ) -> tuple[Bucket, ...]:
        if isinstance(facet.interval, CalendarInterval):
            cast = (
                "v::timestamptz AT TIME ZONE 'UTC'"
                if element.type_name == "datetime"
                else "v::date"
            )
            bucket = Sql(f"date_trunc(%s, {cast})::date", (facet.interval.value,))
        else:
            bucket = Sql(
                "floor(v::numeric / %s) * %s", (facet.interval, facet.interval)
            )
        cursor.execute(
            f"SELECT {bucket.text} AS b, count(DISTINCT doc_id) FROM ({source.text}) AS s "
            "WHERE v IS NOT NULL GROUP BY b ORDER BY b",
            (*bucket.params, *source.params),
        )
        return tuple(
            Bucket(self._bucket_value(element, facet, value), count)
            for value, count in cursor.fetchall()
        )

    @staticmethod
    def _bucket_value(element: Field[Any], facet: HistogramFacet, value: Any) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return value
        if element.type_name == "integer" and float(facet.interval).is_integer():
            return int(value)
        return element.decode(value) if element.type_name == "decimal" else float(value)
