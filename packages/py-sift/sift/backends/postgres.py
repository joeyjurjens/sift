"""PostgreSQL full-text search on one table shared by every index
(``pip install py-sift[sql]`` plus a driver such as ``psycopg``).

Each row holds a prepared document as JSONB plus a ``tsvector`` over its
searchable fields. Text matching uses a GIN index on the vector; equality
filters compile to JSONB containment so a GIN index on the data serves them;
other filters, facets and sorting cast the JSONB values per field type, with
partial expression indexes per index so ranges and sorting stay fast.

The backend creates its table and indexes in ``setup()``, like a search
engine creates its index, so they never need migrations.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": "postgresql+psycopg://localhost/app",  # or "engine": engine
                "config": "english",   # text search configuration
                "fuzzy": False,        # True: typo tolerance via pg_trgm
                "vectors": False,      # True: vector search via pgvector
            },
        },
    }

With Django, use ``django_sift.backends.postgres.PostgresBackend``, which
runs on a Django database instead.
"""

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.types import UserDefinedType

from sift.backends.base import highlight
from sift.backends.base.compiler import Compiler, handles
from sift.backends.base.features import Feature, Features
from sift.backends.base.vectors import find_nearest
from sift.backends.sql.base import (
    NUMERIC,
    PINNED_SCORE,
    Condition,
    Expr,
    SqlBackend,
    TextPart,
    element,
)
from sift.exceptions import ConfigurationError
from sift.query.facets import CalendarInterval, HistogramFacet
from sift.query.nodes import (
    And,
    Autocomplete,
    Everything,
    FieldBoost,
    Fuzzy,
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
from sift.schema.fields import Field, ListField, VectorField
from sift.schema.index import Document
from sift.text import languages

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

_WORD = re.compile(r"\w+")
_RANGED = NUMERIC | {"date", "datetime"}
_HEADLINE_OPTIONS = (
    f"StartSel={highlight.START}, StopSel={highlight.END}, HighlightAll=true"
)
# pgvector operator and the score (higher is closer) it becomes.
_VECTOR_OPERATORS = {
    Similarity.COSINE: ("<=>", lambda d: 1 - d / 2),
    Similarity.DOT_PRODUCT: ("<#>", lambda d: (1 - d) / 2),
    Similarity.L2: ("<->", lambda d: 1 / (1 + sa.func.power(d, 2))),
}
_VECTOR_OPCLASSES = {
    Similarity.COSINE: "vector_cosine_ops",
    Similarity.DOT_PRODUCT: "vector_ip_ops",
    Similarity.L2: "vector_l2_ops",
}


class Vector(UserDefinedType[Any]):
    """pgvector's ``vector`` type, without depending on the pgvector package."""

    cache_ok = True

    def __init__(self, dims: int | None = None) -> None:
        self.dims = dims

    def get_col_spec(self, **kw: Any) -> str:
        return "vector" if self.dims is None else f"vector({self.dims})"


def _key(name: str) -> Any:
    # Field names are inlined, not bound, so query expressions match the
    # expression indexes from setup(). They're Python identifiers, checked
    # here because they enter the SQL text (sub-fields add dots: "author.name").
    if not all(part.isidentifier() for part in name.split(".")):
        raise ValueError(f"Invalid field name {name!r}.")
    return sa.literal_column(f"'{name}'")


class TextCompiler(Compiler[TextPart]):
    """Text nodes as a ``tsvector`` match, a rank and a headline query."""

    def __init__(
        self, backend: "PostgresBackend", index: type["Index"], candidates: Condition
    ) -> None:
        self.backend = backend
        self.index = index
        self.candidates = candidates
        self.default_fields = index.searchable_fields()

    def _config(self, name: str | None = None) -> Expr:
        """A field's text search configuration: its language's, else the
        backend's ``config``."""
        chosen = self.backend.config_for(self.index, name)
        return sa.cast(sa.literal(chosen, sa.Text()), pg.REGCONFIG)

    def _vector(self, name: str) -> Expr:
        return sa.func.to_tsvector(
            self._config(name), sa.func.coalesce(self.backend.scalar(name), "")
        )

    def _text(
        self,
        node: Node,
        fields: tuple[FieldBoost, ...],
        query_in: Callable[[Expr], Expr],
    ) -> TextPart:
        """``query_in(config)`` builds the query in one configuration: each
        field is matched with a query analysed as it was."""
        table = self.backend.table
        if not fields:
            return TextPart(sa.false(), sa.literal(0.0))
        queries = {boost.field: query_in(self._config(boost.field)) for boost in fields}
        if getattr(node, "fields", ()):
            condition = sa.or_(
                *(
                    self._vector(boost.field).op("@@", is_comparison=True)(
                        queries[boost.field]
                    )
                    for boost in fields
                )
            )
        else:
            # The stored vector holds every field, each in its configuration.
            configs = {
                self.backend.config_for(self.index, boost.field) for boost in fields
            }
            combined = [
                query_in(sa.cast(sa.literal(c, sa.Text()), pg.REGCONFIG))
                for c in sorted(configs)
            ]
            query = combined[0]
            for part in combined[1:]:
                query = sa.cast(query.op("||")(part).self_group(), pg.TSQUERY)
            condition = table.c.search.op("@@", is_comparison=True)(query)
        rank = sum(
            (
                boost.boost
                * getattr(sa.func, self.backend.rank)(
                    self._vector(boost.field),
                    queries[boost.field],
                    self.backend.rank_normalization,
                )
                for boost in fields
            ),
            start=sa.literal(0.0),
        )
        return TextPart(condition, rank, lambda name: self._headline(name, query_in))

    def _headline(self, name: str, query_in: Callable[[Expr], Expr]) -> Expr:
        config = self._config(name)
        return sa.func.ts_headline(
            config,
            sa.func.coalesce(self.backend.scalar(name), ""),
            query_in(config),
            _HEADLINE_OPTIONS,
        )

    def _fields(self, node: Match | Phrase | Autocomplete) -> tuple[FieldBoost, ...]:
        return node.fields or self.default_fields

    @handles(Match)
    def match(self, node: Match) -> TextPart:
        words = _WORD.findall(node.text)
        if not words:
            return TextPart(sa.false(), sa.literal(0.0))

        def query_in(config: Expr) -> Expr:
            if node.operator is Operator.AND:
                return sa.func.plainto_tsquery(config, node.text)
            parts = [sa.func.plainto_tsquery(config, word) for word in words]
            query = parts[0]
            for part in parts[1:]:
                query = query.op("||")(part)
            return sa.cast(query.self_group(), pg.TSQUERY)

        return self._text(node, self._fields(node), query_in)

    @handles(Phrase)
    def phrase(self, node: Phrase) -> TextPart:
        return self._text(
            node,
            self._fields(node),
            lambda config: sa.func.phraseto_tsquery(config, node.text),
        )

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> TextPart:
        """All words as lexemes, the last as a prefix (``'vi':*``).

        Words come from ``\\w+``, so quoting them can't inject tsquery syntax.
        """
        words = _WORD.findall(node.text)
        if not words:
            return TextPart(sa.false(), sa.literal(0.0))
        terms = [f"'{word}'" for word in words[:-1]] + [f"'{words[-1]}':*"]
        return self._text(
            node,
            self._fields(node),
            lambda config: sa.func.to_tsquery(config, " & ".join(terms)),
        )

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> TextPart:
        """Trigram word similarity (pg_trgm), so misspellings still match.

        Uses pg_trgm's ``word_similarity_threshold`` (0.6 by default);
        ``distance`` has no trigram equivalent and is ignored.
        """
        fields = node.fields or self.default_fields
        if not fields:
            return TextPart(sa.false(), sa.literal(0.0))
        text = sa.literal(node.text, sa.Text())
        values = [sa.func.coalesce(self.backend.scalar(b.field), "") for b in fields]
        condition = sa.or_(
            *(text.op("<%", is_comparison=True)(value) for value in values)
        )
        rank = sum(
            (
                boost.boost * sa.func.word_similarity(text, value)
                for boost, value in zip(fields, values, strict=True)
            ),
            start=sa.literal(0.0),
        )
        return TextPart(condition, rank)

    @handles(Everything)
    def everything(self, node: Everything) -> TextPart:
        # An expression, not a bare constant: rendered inline (Django's
        # connection), PostgreSQL refuses ORDER BY 0.0.
        return TextPart(sa.true(), sa.cast(sa.literal(0.0), sa.Float))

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
        """The k closest among the filtered documents, via pgvector.

        The vector is read from ``data`` with the same expression as the
        per-index HNSW index, so the planner can use it.
        """
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        table = self.backend.table
        operator, score = _VECTOR_OPERATORS[declared.similarity]
        query = "[" + ",".join(repr(x) for x in node.vector) + "]"
        distance = self.backend.vector(node.field, declared).op(
            operator, return_type=sa.Float()
        )(sa.cast(sa.literal(query, sa.Text()), Vector()))
        closest = (
            sa.select(table.c.doc_id)
            .where(self.candidates, table.c.data.has_key(node.field))
            .order_by(distance)
            .limit(node.k)
        )
        return TextPart(table.c.doc_id.in_(closest), score(distance))

    @handles(And)
    def and_(self, node: And) -> TextPart:
        return self._combine(node.children, sa.and_, "&&")

    @handles(Or)
    def or_(self, node: Or) -> TextPart:
        return self._combine(node.children, sa.or_, "||")

    @handles(Not)
    def not_(self, node: Not) -> TextPart:
        inner = self.compile(node.child)
        return TextPart(sa.not_(inner.condition), sa.literal(0.0))

    def _combine(
        self, children: tuple[Node, ...], logic: Any, operator: str
    ) -> TextPart:
        parts = [self.compile(child) for child in children]
        highlighters = [part.highlight for part in parts if part.highlight is not None]

        def headline(name: str) -> Expr:
            # The first highlightable part marks its terms; good enough for
            # combined queries, which rarely highlight.
            return highlighters[0](name)

        return TextPart(
            logic(*(part.condition for part in parts)),
            sum((part.rank for part in parts), start=sa.literal(0.0)),
            headline if highlighters else None,
        )


class PostgresBackend(SqlBackend):
    family = "postgres"
    dialect_name = "postgresql"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_LANGUAGE,
                Feature.PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO,
                Feature.RANKING_BOOST,
                Feature.COLLAPSE,
                Feature.ANALYZE,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
                Feature.CURSOR_PAGINATION,
                Feature.CURSOR_BY_RELEVANCE,
            }
        ),
        emulated=frozenset({Feature.FACET_SEARCH}),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.config: str = self.options.get("config", "english")
        self.rank: str = self.options.get("rank", "ts_rank")
        if self.rank not in ("ts_rank", "ts_rank_cd"):
            raise ConfigurationError(
                f"OPTIONS['rank'] is 'ts_rank' or 'ts_rank_cd', not {self.rank!r}."
            )
        self.rank_normalization: int = int(self.options.get("rank_normalization", 0))
        if not 0 <= self.rank_normalization <= 63:
            raise ConfigurationError(
                "OPTIONS['rank_normalization'] is a sum of PostgreSQL's "
                "normalization flags (0 to 63)."
            )
        vector_index = dict(self.options.get("vector_index", {}))
        unknown = set(vector_index) - {"m", "ef_construction", "ef_search"}
        if unknown:
            raise ConfigurationError(
                f"OPTIONS['vector_index'] takes m, ef_construction and ef_search, "
                f"not {', '.join(sorted(unknown))}."
            )
        self.hnsw_build: dict[str, int] = {
            key: int(vector_index[key])
            for key in ("m", "ef_construction")
            if key in vector_index
        }
        self.ef_search: int | None = (
            int(vector_index["ef_search"]) if "ef_search" in vector_index else None
        )
        self.fuzzy: bool = self.options.get("fuzzy", False)
        self.vectors: bool = self.options.get("vectors", False)
        self._iterative: bool | None = None
        # Fuzzy matching and spelling suggestions both need pg_trgm.
        extra = {Feature.TEXT_FUZZY, Feature.SUGGEST} if self.fuzzy else set()
        if self.vectors:
            extra.add(Feature.VECTOR_SEARCH)
        if extra:
            self.features = replace(
                type(self).features, supported=type(self).features.supported | extra
            )

    def build_table(self, metadata: sa.MetaData) -> sa.Table:
        name = self.table_name
        table = sa.Table(
            name,
            metadata,
            sa.Column("index_name", sa.Text(), primary_key=True),
            sa.Column("doc_id", sa.Text(), primary_key=True),
            sa.Column("data", pg.JSONB(), nullable=False),
            sa.Column("search", pg.TSVECTOR(), nullable=False),
        )
        sa.Index(f"{name}_search", table.c.search, postgresql_using="gin")
        sa.Index(
            f"{name}_data",
            table.c.data,
            postgresql_using="gin",
            postgresql_ops={"data": "jsonb_path_ops"},
        )
        return table

    def scalar(self, name: str) -> Expr:
        return self.table.c.data.op("->>", return_type=sa.Text())(_key(name))

    def list_values(self, name: str) -> Any:
        return sa.func.jsonb_array_elements_text(
            self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        ).table_valued("value")

    def element_values(self, name: str) -> Any:
        return sa.func.jsonb_array_elements(
            self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        ).table_valued(sa.column("value", pg.JSONB()))

    def element_value(self, element: Expr, attr: str) -> Expr:
        return element.op("->>", return_type=sa.Text())(_key(attr))

    def vector(self, name: str, declared: VectorField) -> Expr:
        json_value = self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        return sa.cast(sa.cast(json_value, sa.Text()), Vector(declared.dims))

    def cast(self, expr: Expr, declared: Field[Any]) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(expr, sa.Numeric())
        if declared.type_name == "boolean":
            return sa.cast(expr, sa.Boolean())
        return expr

    def value(self, declared: Field[Any], value: Any) -> Expr:
        encoded = declared.to_json(value)
        if declared.type_name in NUMERIC:
            return sa.cast(sa.literal(str(encoded), sa.Text()), sa.Numeric())
        if declared.type_name == "boolean":
            return sa.literal(bool(encoded), sa.Boolean())
        return sa.literal(
            encoded if isinstance(encoded, str) else str(encoded), sa.Text()
        )

    def bind(self, declared: Field[Any], value: Any) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(sa.literal(str(value), sa.Text()), sa.Numeric())
        if declared.type_name == "boolean":
            return sa.literal(value, sa.Boolean())
        return sa.literal(value, sa.Text())

    def equals(self, index: type["Index"], name: str, value: Any) -> Condition | None:
        declared = index.get_field(name)
        inner = element(declared)
        if inner.type_name == "decimal":
            return None  # "1.50" and "1.5" are equal numbers but not equal JSON
        encoded = inner.to_json(value)
        document = [encoded] if isinstance(declared, ListField) else encoded
        # Containment, so the GIN index on data serves equality filters.
        return self.table.c.data.op("@>", is_comparison=True)(
            sa.cast(sa.literal(json.dumps({name: document}), sa.Text()), pg.JSONB())
        )

    def has_value(self, name: str, is_list: bool) -> Condition:
        value = self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        if is_list:
            return sa.func.jsonb_array_length(value) > 0
        return sa.func.jsonb_typeof(value) != "null"

    def starts_with(self, expr: Expr, prefix: str) -> Condition:
        return expr.startswith(prefix, autoescape=True)

    def coordinates(self, name: str) -> tuple[Expr, Expr]:
        point = self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        return (
            sa.cast(point.op("->>", return_type=sa.Text())("lat"), sa.Float()),
            sa.cast(point.op("->>", return_type=sa.Text())("lon"), sa.Float()),
        )

    def distance_km(self, name: str, lat: float, lon: float) -> Expr:
        point_lat, point_lon = self.coordinates(name)
        f = sa.func
        return (
            6371.0
            * 2
            * f.asin(
                f.sqrt(
                    f.power(f.sin(f.radians(point_lat - lat) / 2), 2)
                    + f.cos(f.radians(lat))
                    * f.cos(f.radians(point_lat))
                    * f.power(f.sin(f.radians(point_lon - lon) / 2), 2)
                )
            )
        )

    def compile_text(
        self, index: type["Index"], node: Node, candidates: Condition
    ) -> tuple[TextPart, sa.FromClause]:
        return TextCompiler(self, index, candidates).compile(node), self.table

    def before_search(self, spec: "SearchSpec") -> None:
        # HNSW scans stop after ef_search candidates, so a filtered search
        # could return fewer than k hits. Iterative scans (pgvector 0.8+)
        # keep scanning until enough rows pass the filters.
        if find_nearest(spec.query) is None:
            return
        if self.iterative_scans():
            self.run(sa.text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        if self.ef_search is not None:
            self.run(sa.text(f"SET LOCAL hnsw.ef_search = {self.ef_search:d}"))

    def iterative_scans(self) -> bool:
        if self._iterative is None:
            rows = self.run(
                sa.text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            version = (
                tuple(int(part) for part in rows[0][0].split(".")[:2]) if rows else ()
            )
            self._iterative = version >= (0, 8)
        return self._iterative

    def boost_factor(self, index: type["Index"], boost: Boost) -> Expr:
        value = self.scalar(boost.field)
        if boost.half_life is None:
            number = sa.func.greatest(sa.cast(value, sa.Float()), 0.0)
            return boost.weight * sa.func.ln(1 + number)
        moment = sa.cast(value, sa.DateTime(timezone=True))
        age = sa.func.extract("epoch", sa.func.now()) - sa.func.extract("epoch", moment)
        return boost.weight * sa.func.power(
            0.5, sa.func.greatest(age, 0.0) / boost.half_life
        )

    def null_score(self) -> Expr:
        return sa.cast(sa.null(), sa.Float())

    def setup(self, index: type["Index"]) -> None:
        with self.connection.atomic():
            if self.fuzzy:
                self.run(sa.text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            if self.vectors:
                self.run(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            self.run(CreateTable(self.table, if_not_exists=True))
            for table_index in self.table.indexes:
                self.run(CreateIndex(table_index, if_not_exists=True))
            for statement in self.field_indexes(index):
                self.run(statement)

    def _index_name(self, index: type["Index"], field_name: str) -> str:
        digest = hashlib.sha1(f"{index._meta.name}.{field_name}".encode()).hexdigest()
        return f"{self.table_name}_{digest[:12]}"

    def field_indexes(self, index: type["Index"]) -> list[sa.Executable]:
        """Partial expression indexes for one index's range filters, sorting and vectors.

        Equality is already served by the GIN index on ``data``; these cover
        ``<``/``>``/ranges and ORDER BY on sortable and numeric/date fields.
        They're built from the same expressions queries use, so they match.
        """
        statements: list[sa.Executable] = []
        only_this = self.table.c.index_name == sa.literal_column(
            "'" + index._meta.name.replace("'", "''") + "'"
        )
        for name, declared in index.get_fields().items():
            if isinstance(declared, VectorField):
                if self.vectors:
                    statements.append(
                        self._vector_index(index, name, declared, only_this)
                    )
                continue
            ranged = declared.filterable and declared.type_name in _RANGED
            if isinstance(declared, ListField) or not (declared.sortable or ranged):
                continue
            expression = sa.Index(
                self._index_name(index, name),
                self.cast(self.scalar(name), declared),
                postgresql_where=only_this,
            )
            statements.append(CreateIndex(expression, if_not_exists=True))
            # Per-index, so not part of the shared table's own indexes.
            self.table.indexes.discard(expression)
        return statements

    def _vector_index(
        self,
        index: type["Index"],
        name: str,
        declared: VectorField,
        only_this: Condition,
    ) -> sa.Executable:
        """A partial HNSW index over one index's vectors in the shared table."""
        dialect = pg.dialect()

        def literal(expr: Any) -> str:
            return str(
                expr.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
            )

        has_field = self.table.c.data.has_key(sa.literal_column(f"'{name}'"))
        vector = literal(self.vector(name, declared)).replace(f"{self.table_name}.", "")
        where = literal(sa.and_(only_this, has_field)).replace(
            f"{self.table_name}.", ""
        )
        return sa.text(
            f'CREATE INDEX IF NOT EXISTS "{self._index_name(index, name)}" '
            f'ON "{self.table_name}" USING hnsw (({vector}) '
            f"{_VECTOR_OPCLASSES[declared.similarity]}){self._hnsw_with()} "
            f"WHERE {where}"
        )

    def _hnsw_with(self) -> str:
        """HNSW build parameters (``OPTIONS["vector_index"]``), as SQL."""
        if not self.hnsw_build:
            return ""
        options = ", ".join(
            f"{key} = {value:d}" for key, value in self.hnsw_build.items()
        )
        return f" WITH ({options})"

    def config_for(self, index: type["Index"], name: str | None) -> str:
        """The text search configuration for a field: its language's, where
        PostgreSQL ships one, else ``config``."""
        if name is not None:
            declared = index.get_fields().get(name)
            inner = getattr(declared, "inner", declared)
            found = languages.get(getattr(inner, "language", None))
            if found is not None and found.postgres:
                return found.postgres
        return self.config

    def search_texts(
        self, index: type["Index"], data: Mapping[str, Any]
    ) -> dict[str, str]:
        """The searchable text, by configuration: each field's in its own."""
        texts: dict[str, list[str]] = {}
        for boost in index.searchable_fields():
            value = data.get(boost.field)
            found = texts.setdefault(self.config_for(index, boost.field), [])
            if isinstance(value, list | tuple):
                found.extend(str(item) for item in value if item is not None)
            elif value is not None:
                found.append(str(value))
        return {config: "\n".join(values) for config, values in texts.items()}

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        table = self.table
        # One vector per configuration in play, concatenated: each field's
        # words stemmed in its language.
        configs = sorted(
            {self.config_for(index, b.field) for b in index.searchable_fields()}
        ) or [self.config]
        vectors = [
            sa.func.to_tsvector(
                sa.cast(sa.literal(config, sa.Text()), pg.REGCONFIG),
                sa.bindparam(f"text_{n}", type_=sa.Text()),
            )
            for n, config in enumerate(configs)
        ]
        search = vectors[0]
        for vector in vectors[1:]:
            search = search.op("||")(vector)
        statement = pg.insert(table).values(
            index_name=sa.bindparam("index_name", type_=sa.Text()),
            doc_id=sa.bindparam("doc_id", type_=sa.Text()),
            data=sa.cast(sa.bindparam("data", type_=sa.Text()), pg.JSONB()),
            search=search,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.index_name, table.c.doc_id],
            set_={"data": statement.excluded.data, "search": statement.excluded.search},
        )
        rows = [
            {
                "index_name": name,
                "doc_id": doc.id,
                "data": json.dumps(index.to_json(doc.data)),
                **{
                    f"text_{n}": texts.get(config, "")
                    for n, config in enumerate(configs)
                },
            }
            for doc in docs
            for texts in [self.search_texts(index, doc.data)]
        ]
        with self.connection.atomic():
            return self.connection.executemany(statement, rows)

    def remove(self, name: str, ids: list[str]) -> int:
        table = self.table
        executed = self.connection.execute(
            sa.delete(table).where(
                table.c.index_name == name,
                table.c.doc_id == sa.any_(sa.literal(ids, pg.ARRAY(sa.Text()))),
            )
        )
        return executed.rowcount

    def remove_all(self, name: str) -> int:
        table = self.table
        return self.connection.execute(
            sa.delete(table).where(table.c.index_name == name)
        ).rowcount

    def replace(self, name: str, staging: str) -> None:
        table = self.table
        with self.connection.atomic():
            self.run(sa.delete(table).where(table.c.index_name == name))
            self.run(
                sa.update(table)
                .where(table.c.index_name == staging)
                .values(index_name=name)
            )

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        """The lexemes ``config`` makes of ``text``, in order (``ts_debug``)."""
        rows = self.run(
            sa.text(
                "SELECT lexeme FROM ts_debug(CAST(:config AS regconfig), :text), "
                "unnest(lexemes) AS lexeme WHERE lexemes IS NOT NULL"
            ).bindparams(config=self.config, text=text)
        )
        return [row[0] for row in rows]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Indexed words similar to each typed one, by trigram similarity (pg_trgm).

        Reads the index's documents for each word, so keep it for searches
        that found little, as "did you mean" is used.
        """
        table = self.table
        text = sa.func.lower(
            sa.func.concat_ws(" ", *(self.scalar(name) for name in fields))
        )
        tokens = (
            sa.func.regexp_split_to_table(text, "[^[:alnum:]_]+")
            .table_valued("w")
            .render_derived()
        )
        found = {}
        for word in words:
            rows = self.run(
                sa.select(tokens.c.w, sa.func.count(sa.distinct(table.c.doc_id)))
                .select_from(table)
                .join(tokens, sa.true())
                .where(
                    table.c.index_name == index._meta.name,
                    tokens.c.w.op("%", is_comparison=True)(word),
                )
                .group_by(tokens.c.w)
            )
            found[word] = dict(rows)
        return found

    def facet_key(self, declared: Field[Any], value: Any) -> Any:
        return str(declared.to_json(value))  # ->> returns text

    def histogram_bucket(
        self, declared: Field[Any], facet: HistogramFacet, v: Expr
    ) -> Expr:
        if isinstance(facet.interval, CalendarInterval):
            moment = (
                sa.func.timezone("UTC", sa.cast(v, sa.DateTime(timezone=True)))
                if declared.type_name == "datetime"
                else sa.cast(v, sa.Date())
            )
            return sa.cast(sa.func.date_trunc(facet.interval.value, moment), sa.Date())
        interval = sa.literal(facet.interval, sa.Numeric())
        return sa.func.floor(sa.cast(v, sa.Numeric()) / interval) * interval

    def bucket_value(
        self, declared: Field[Any], facet: HistogramFacet, value: Any
    ) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return value
        if declared.type_name == "integer" and float(facet.interval).is_integer():
            return int(value)
        return (
            declared.decode(value) if declared.type_name == "decimal" else float(value)
        )
