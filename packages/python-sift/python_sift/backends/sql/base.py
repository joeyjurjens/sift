"""What the SQL backends share: filters, sorting, keyset pagination, facets,
staged rebuilds and turning rows into results.

Every index lives in one documents table (``index_name``, ``doc_id``,
``data`` as JSON); a dialect subclass adds its text search columns or
tables and says how to read a field, cast it and compare it.
"""

import json
import operator
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import reduce
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, Self

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import TableValuedAlias

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.compiler import Compiler, handles
from python_sift.backends.base.facet_values import ValuePage, value_matches
from python_sift.backends.base.health import Issue, unreachable
from python_sift.backends.base.loops import PerLoop
from python_sift.backends.base.pinning import pin_score
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.backends.sql.connection import EngineConnection, SqlConnection
from python_sift.display import highlight
from python_sift.exceptions import ConfigurationError, InvalidCursor
from python_sift.query import ranking
from python_sift.query.facets import (
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.nodes import (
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
    Node,
    Not,
    Or,
    Phrase,
    Pinned,
    Range,
    StartsWith,
    TextNode,
    ValueMatch,
    Within,
)
from python_sift.query.ranking import ValueBoost
from python_sift.query.sorting import SCORE
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results, Stats
from python_sift.schema.fields import Field, ListField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type Expr = ColumnElement[Any]
type Condition = ColumnElement[bool]

NUMERIC = frozenset({"integer", "float", "decimal"})
_OPPOSITE = {
    Comparison.GT: Comparison.LTE,
    Comparison.GTE: Comparison.LT,
    Comparison.LT: Comparison.GTE,
    Comparison.LTE: Comparison.GT,
}
_OPERATORS: dict[Comparison, Callable[[Expr, Expr], Condition]] = {
    Comparison.EQ: lambda a, b: a == b,
    Comparison.NE: lambda a, b: a != b,
    Comparison.GT: lambda a, b: a > b,
    Comparison.GTE: lambda a, b: a >= b,
    Comparison.LT: lambda a, b: a < b,
    Comparison.LTE: lambda a, b: a <= b,
}


class Highlighter(Protocol):
    """A field name's highlighted fragment. ``a | b`` marks what either
    marks, so a combined query (typed syntax, a profile's ways of matching)
    highlights all of its words."""

    def __call__(self, name: str) -> Expr: ...

    def __or__(self, other: Self) -> Self: ...


@dataclass
class TextPart:
    """A compiled text query: which rows match, their rank, how to highlight."""

    condition: Condition
    rank: Expr
    highlight: Highlighter | None = None
    """None under a negation."""


@dataclass
class SqlRequest:
    """The query before it runs; ``Search.native()`` hooks receive and may edit it.

    ``where`` holds SQLAlchemy conditions over ``table`` (the documents table),
    so hooks add anything SQLAlchemy can express: ``request.where.append(
    request.table.c.data["kind"].astext == "cabin")`` on PostgreSQL.
    """

    table: sa.Table
    source: sa.FromClause
    where: list[Condition]
    order_by: list[Any]
    score: Expr
    limit: int
    offset: int
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SortKey:
    """One ORDER BY key, and how to bind a cursor value to compare against it."""

    expr: Expr
    descending: bool
    bind: Callable[[Any], Expr]


def no_rank() -> Expr:
    """A rank of zero. An expression, not a bare constant: rendered inline
    (Django's connection), PostgreSQL refuses ORDER BY 0.0."""
    return sa.cast(sa.literal(0.0), sa.Float)


def order_clause(keys: Sequence[SortKey]) -> list[Any]:
    return [
        (key.expr.desc() if key.descending else key.expr.asc()).nulls_last()
        for key in keys
    ]


def after_clause(keys: Sequence[SortKey], values: Sequence[Any]) -> Condition:
    """Rows strictly after ``values`` in the ``keys`` order (keyset pagination).

    For keys (a, b, id) that's ``a > x OR (a = x AND b > y) OR (a = x AND
    b = y AND id > z)``, with each comparison following its key's direction
    and nulls sorting last.
    """
    if len(values) != len(keys):
        raise InvalidCursor("This cursor doesn't match the search's sort.")
    clauses = []
    for position, key in enumerate(keys):
        later = _later(key, values[position])
        if later is not None:
            equal = [_equal(keys[i], values[i]) for i in range(position)]
            clauses.append(sa.and_(*equal, later))
    return sa.or_(*clauses) if clauses else sa.false()


def _equal(key: SortKey, value: Any) -> Condition:
    return key.expr.is_(None) if value is None else key.expr == key.bind(value)


def _later(key: SortKey, value: Any) -> Condition | None:
    if value is None:
        return None  # nulls sort last: nothing comes after a null but more nulls
    bound = key.bind(value)
    later = key.expr < bound if key.descending else key.expr > bound
    return sa.or_(later, key.expr.is_(None))


def cursor_values(values: Sequence[Any]) -> tuple[Any, ...]:
    """Sort values as JSON-compatible cursor data; decimals keep their precision."""
    return tuple(
        str(value) if isinstance(value, Decimal) else value for value in values
    )


def negated(condition: Condition) -> Condition:
    """The rows ``condition`` isn't true for. SQL's own NOT leaves out those
    it's null for, which lack the value it compares."""
    return sa.not_(sa.func.coalesce(condition, sa.false()))


class FilterCompiler(Compiler[Condition]):
    """Filter nodes as conditions; the backend says how fields read and compare.

    A condition on a missing value can be null. In a WHERE, and joined by AND
    and OR, that's as good as false; ``not_`` sees to negations.
    """

    def __init__(self, backend: "SqlBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index

    def on_values(
        self, name: str, condition: Callable[[Expr, Field[Any]], Condition]
    ) -> Condition:
        """Apply ``condition`` to a field's value, or to any element of a list."""
        declared = self.index.get_field(name)
        if isinstance(declared, ListField):
            values = self.backend.list_values(name)
            inner = condition(values.c.value, declared.inner)
            return sa.exists(sa.select(sa.literal(1)).select_from(values).where(inner))
        return condition(self.backend.scalar(name), declared)

    def fast_equals(self, node: Compare) -> Condition | None:
        return self.backend.equals(self.index, node.field, node.value)

    @handles(Within)
    def within(self, node: Within) -> Condition:
        elements = self.backend.element_values(node.path)
        scoped = ElementFilterCompiler(self.backend, self.index, node.path, elements)
        condition = scoped.compile(node.child)
        return sa.exists(
            sa.select(sa.literal(1)).select_from(elements).where(condition)
        )

    @handles(And)
    def and_(self, node: And) -> Condition:
        return sa.and_(*(self.compile(child) for child in node.children))

    @handles(Or)
    def or_(self, node: Or) -> Condition:
        return sa.or_(*(self.compile(child) for child in node.children))

    @handles(Not)
    def not_(self, node: Not) -> Condition:
        child = node.child
        if isinstance(child, Not):
            return self.compile(child.child)
        if isinstance(child, And):
            parts = (self.not_(Not(part)) for part in child.children)
            return sa.or_(sa.false(), *parts)
        if isinstance(child, Or):
            parts = (self.not_(Not(part)) for part in child.children)
            return sa.and_(sa.true(), *parts)
        if (
            isinstance(child, Compare)
            and child.op in _OPPOSITE
            and not isinstance(self.index.get_field(child.field), ListField)
        ):
            return self._not_ordered(child)
        return negated(self.compile(child))

    def _not_ordered(self, node: Compare) -> Condition:
        """The opposite comparison, or no value: unlike a negation, an index
        on the field can serve both."""
        opposite = _OPERATORS[_OPPOSITE[node.op]]
        backend = self.backend

        def outside(expr: Expr, declared: Field[Any]) -> Condition:
            stored = backend.cast(expr, declared)
            bound = backend.value(declared, node.value)
            return sa.or_(opposite(stored, bound), stored.is_(None))

        return self.on_values(node.field, outside)

    @handles(Compare)
    def compare(self, node: Compare) -> Condition:
        if node.op is Comparison.NE:
            # Missing values count as "not equal", as in the search engines.
            return negated(self.compare(replace(node, op=Comparison.EQ)))
        if node.op is Comparison.EQ:
            fast = self.fast_equals(node)
            if fast is not None:
                return fast
        compare = _OPERATORS[node.op]
        backend = self.backend
        return self.on_values(
            node.field,
            lambda expr, declared: compare(
                backend.cast(expr, declared), backend.value(declared, node.value)
            ),
        )

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Condition:
        if not node.values:
            return sa.false()
        return sa.or_(
            *(
                self.compare(Compare(node.field, Comparison.EQ, value))
                for value in node.values
            )
        )

    @handles(Range)
    def range(self, node: Range) -> Condition:
        node = node.for_type(self.index.get_field(node.field).element.type_name)

        def between(expr: Expr, declared: Field[Any]) -> Condition:
            stored = self.backend.cast(expr, declared)
            return sa.and_(
                sa.true(),
                *(
                    _OPERATORS[op](stored, self.backend.value(declared, value))
                    for op, value in (
                        (Comparison.GTE, node.gte),
                        (Comparison.LTE, node.lte),
                        (Comparison.LT, node.lt),
                    )
                    if value is not None
                ),
            )

        return self.on_values(node.field, between)

    @handles(Exists)
    def exists(self, node: Exists) -> Condition:
        declared = self.index.get_field(node.field)
        return self.backend.has_value(node.field, isinstance(declared, ListField))

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Condition:
        return self.on_values(
            node.field, lambda expr, _: self.backend.starts_with(expr, node.value)
        )

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Condition:
        return self.backend.within(node)

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> Condition:
        lat, lon = self.backend.coordinates(node.field)
        across = (
            sa.and_(lon >= node.left, lon <= node.right)
            if node.left <= node.right
            else sa.or_(lon >= node.left, lon <= node.right)
        )
        return sa.and_(lat >= node.bottom, lat <= node.top, across)

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> Condition:
        # Ray casting in plain SQL, one term per edge, so no geo extension
        # is needed. Horizontal edges never cross the ray and are skipped,
        # which also keeps divisions by zero out of the expression.
        lat, lon = self.backend.coordinates(node.field)
        crossings = []
        for (lat1, lon1), (lat2, lon2) in node.edges():
            if lat1 == lat2:
                continue
            slope = (lon2 - lon1) / (lat2 - lat1)
            crossing = sa.literal(slope) * (lat - sa.literal(lat1)) + sa.literal(lon1)
            crossings.append(
                sa.case(
                    (sa.and_((lat > lat1) != (lat > lat2), lon < crossing), 1),
                    else_=0,
                )
            )
        total = sum(crossings[1:], crossings[0])
        return sa.and_(lat.is_not(None), total % 2 == 1)

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Condition:
        if not node.ids:
            return sa.false()
        return self.backend.table.c.doc_id.in_(node.ids)

    @handles(TextNode)
    def text(self, node: TextNode) -> Condition:
        raise TypeError("Text queries belong in search(), not filter().")


class ElementFilterCompiler(FilterCompiler):
    """Filters on one element of a nested field (inside ``match()``)."""

    def __init__(
        self,
        backend: "SqlBackend",
        index: type["Index"],
        path: str,
        elements: TableValuedAlias,
    ) -> None:
        super().__init__(backend, index)
        self.prefix = f"{path}."
        self.elements = elements

    def element_value(self, name: str) -> tuple[Expr, Field[Any]]:
        attr = name.removeprefix(self.prefix)
        return (
            self.backend.element_value(self.elements.c.value, attr),
            self.index.get_field(name).element,
        )

    def on_values(
        self, name: str, condition: Callable[[Expr, Field[Any]], Condition]
    ) -> Condition:
        return condition(*self.element_value(name))

    def fast_equals(self, node: Compare) -> Condition | None:
        return None

    @handles(Exists)
    def exists(self, node: Exists) -> Condition:
        expr, _ = self.element_value(node.field)
        return expr.is_not(None)


class SqlTextCompiler[B: "SqlBackend"](Compiler[TextPart]):
    """Text nodes as a ``TextPart``; dialects add how words match.

    What doesn't depend on the dialect lives here: boolean logic over the
    parts, pinning, matching everything and the k-nearest shape.
    """

    def __init__(self, backend: B, index: type["Index"], candidates: Condition) -> None:
        self.backend = backend
        self.index = index
        self.candidates = candidates
        """The search's filters, so nearest() picks its k among the filtered."""
        self.default_fields = index.searchable_fields()

    def fields_of(self, node: TextNode) -> tuple[FieldBoost, ...]:
        return node.fields or self.default_fields

    @staticmethod
    def empty() -> TextPart:
        """Matches nothing: a query without words, or without fields."""
        return TextPart(sa.false(), no_rank())

    @staticmethod
    def combine(parts: Sequence[TextPart], logic: Callable[..., Condition]) -> TextPart:
        """Parts joined by ``logic``, ranked by their summed ranks, marking
        what any of them marks."""
        highlighters = [part.highlight for part in parts if part.highlight is not None]
        return TextPart(
            logic(*(part.condition for part in parts)),
            sum((part.rank for part in parts), start=sa.literal(0.0)),
            reduce(operator.or_, highlighters) if highlighters else None,
        )

    def closest(
        self, k: int, present: Condition, closeness: Any, score: Expr
    ) -> TextPart:
        """The ``k`` closest rows (ordered by ``closeness``) among the
        filtered ones that have a vector (``present``), ranked by ``score``."""
        table = self.backend.table
        closest = (
            sa.select(table.c.doc_id)
            .where(self.candidates, present)
            .order_by(closeness)
            .limit(k)
        )
        return TextPart(table.c.doc_id.in_(closest), score)

    @handles(Everything)
    def everything(self, node: Everything) -> TextPart:
        return TextPart(sa.true(), no_rank())

    @handles(Pinned)
    def pinned(self, node: Pinned) -> TextPart:
        """Pinned documents match regardless, and outrank everything in their order."""
        organic = self.compile(node.query)
        if not node.ids:
            return organic
        doc_id = self.backend.table.c.doc_id
        rank = sa.case(
            {doc: pin_score(position) for position, doc in enumerate(node.ids)},
            value=doc_id,
            else_=organic.rank,
        )
        return TextPart(
            sa.or_(organic.condition, doc_id.in_(node.ids)), rank, organic.highlight
        )

    @handles(ValueMatch)
    def value_match(self, node: ValueMatch) -> TextPart:
        """The field's own words rank the match, as for text, kept to the
        documents whose whole value is equal (or starts with it)."""
        read = (FieldBoost(node.field, node.boost),)
        filters = FilterCompiler(self.backend, self.index)
        exact = self._kept(
            self.compile(Phrase(node.value, fields=read)),
            filters.compile(Compare(node.field, Comparison.EQ, node.value)),
        )
        if not node.prefix:
            return exact
        start = self._kept(
            self.compile(Autocomplete(node.value, fields=read)),
            filters.compile(StartsWith(node.field, node.value)),
        )
        # An equal value matches both, so it ranks first.
        return self.combine([exact, start], sa.or_)

    @staticmethod
    def _kept(part: TextPart, condition: Condition) -> TextPart:
        kept = sa.and_(part.condition, condition)
        return TextPart(kept, sa.case((kept, part.rank), else_=0.0), part.highlight)

    @handles(And)
    def and_(self, node: And) -> TextPart:
        return self.combine([self.compile(child) for child in node.children], sa.and_)

    @handles(Or)
    def or_(self, node: Or) -> TextPart:
        return self.combine([self.compile(child) for child in node.children], sa.or_)

    @handles(Not)
    def not_(self, node: Not) -> TextPart:
        inner = self.compile(node.child)
        return TextPart(negated(inner.condition), no_rank())


REBUILDING = "__sift_rebuilding__"
"""Document id of the row that marks a running rebuild under its staging name."""


class StagedRebuild(Rebuild["SqlBackend"]):
    """Rebuild into rows under a staging name, then swap them in one transaction.

    A marker row under the staging name tells every process a rebuild is
    running, so their writes go to the staged rows too.
    """

    def __init__(self, backend: "SqlBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.target = staging_name(index)
        backend.setup(index)
        backend.remove_all(self.target)  # leftovers of an interrupted rebuild
        backend.write(self.target, index, [Document(REBUILDING, {})])

    def upsert(self, docs: list[Document]) -> WriteResult:
        return self.backend._upsert_into(self.target, self.index, docs)

    def promote(self) -> None:
        backend = self.backend
        with backend.connection.atomic():
            backend.remove(self.target, [REBUILDING])
            backend.replace(self.index._meta.name, self.target)

    def abort(self) -> None:
        self.backend.remove_all(self.target)


def staging_name(index: type["Index"]) -> str:
    return f"{index._meta.name}#rebuild"


class SqlBackend(BaseBackend):
    """A search backend on a SQL database, through SQLAlchemy Core.

    ``OPTIONS``: ``url`` (a SQLAlchemy URL) or ``engine`` (an ``Engine``), and
    ``table`` (default ``"sift_documents"``). Integrations override
    ``make_connection()`` to use their own connections instead.
    """

    request_kind = "sql"
    dialect_name: ClassVar[str] = ""
    facet_offsets = True
    async_capable: ClassVar[bool] = False
    """Whether the dialect may run searches on an async engine
    (``async_url``/``async_engine``); else async work runs in a thread."""
    number_type: ClassVar[type[sa.types.TypeEngine[Any]]] = sa.Numeric
    """The SQL type numbers compare and sort as."""
    refusals: ClassVar[frozenset[str]] = frozenset(
        {
            "DataError",
            "NotSupportedError",
            "ProgrammingError",
            # PostgreSQL's own names for a statement past its limits.
            "ProgramLimitExceeded",
            "StatementTooComplex",
        }
    )
    """The DB-API errors that are about the statement, not the connection."""

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.table_name: str = self.options.get("table", "sift_documents")
        if not self.table_name.replace("_", "").isalnum():
            raise ConfigurationError(f"Invalid table name {self.table_name!r}.")
        self.metadata = sa.MetaData()
        self.table = self.build_table(self.metadata)
        self._connection: SqlConnection | None = None
        self._owned_engines: PerLoop[AsyncEngine] | None = None

    @property
    def connection(self) -> SqlConnection:
        if self._connection is None:
            connection = self.make_connection()
            self.prepare(connection)
            self._connection = connection
        return self._connection

    def make_connection(self) -> SqlConnection:
        engine = self.options.get("engine")
        if engine is None:
            url = self.options.get("url")
            if url is None:
                raise ConfigurationError(
                    f"Search backend {self.alias!r} needs OPTIONS['url'] or "
                    "OPTIONS['engine']."
                )
            engine = sa.create_engine(url)
        if engine.dialect.name != self.dialect_name:
            raise ConfigurationError(
                f"Search backend {self.alias!r} needs a {self.dialect_name} "
                f"database, got {engine.dialect.name}."
            )
        return EngineConnection(engine, self._async_engines())

    def _async_engines(self) -> Callable[[], AsyncEngine] | None:
        """Async engines for async searches that don't block the event loop:
        ``OPTIONS["async_engine"]`` as given, or one per event loop made from
        ``async_url``."""
        if not self.async_capable:
            return None
        given: AsyncEngine | None = self.options.get("async_engine")
        if given is not None:
            return lambda: given
        url = self.options.get("async_url")
        if url is None:
            return None
        from sqlalchemy.ext.asyncio import create_async_engine

        if self._owned_engines is None:
            self._owned_engines = PerLoop(lambda: create_async_engine(url))
        return self._owned_engines.get

    async def run_blocking[T](self, work: Callable[[], T]) -> T:
        return await self.connection.run_async(work)

    def prepare(self, connection: SqlConnection) -> None:
        """Set up a new connection, e.g. register SQL functions."""

    def check(self) -> list[Issue]:
        try:
            self.run(sa.select(sa.literal(1)))
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            # Named by its alias, not its URL, which may hold the password.
            database = (
                f"The {self.dialect_name} database of search backend {self.alias!r}"
            )
            return [unreachable(database, exc)]
        return []

    def close(self) -> None:
        self._owned_engines = None
        self._close_sync()

    async def aclose(self) -> None:
        self._close_sync()
        if self._owned_engines is not None:
            engine = self._owned_engines.pop()
            if engine is not None:
                await engine.dispose()

    def _close_sync(self) -> None:
        connection = self._connection
        if isinstance(connection, EngineConnection) and "engine" not in self.options:
            connection.engine.dispose()
        self._connection = None

    def refused(self, error: Exception) -> bool:
        # By name: frameworks wrap the driver's errors in their own classes.
        inner = getattr(error, "orig", None) or error.__cause__
        kinds = {
            kind.__name__
            for one in (error, inner)
            if one is not None
            for kind in type(one).__mro__
        }
        return bool(kinds & self.refusals) or super().refused(error)

    def run(self, statement: sa.Executable) -> list[tuple[Any, ...]]:
        return self.connection.execute(statement).rows

    def build_table(self, metadata: sa.MetaData) -> sa.Table:
        raise NotImplementedError

    def scalar(self, name: str) -> Expr:
        """A field's stored value (one value; lists use ``list_values``)."""
        raise NotImplementedError

    def list_values(self, name: str) -> TableValuedAlias:
        """A list field's elements, as a table-valued function with column ``value``."""
        raise NotImplementedError

    def element_values(self, name: str) -> TableValuedAlias:
        """A nested field's elements, as a table-valued function with column
        ``value`` holding each element (a JSON object)."""
        raise NotImplementedError

    def element_value(self, element: Expr, attr: str) -> Expr:
        """One value of an element from ``element_values``, read like ``scalar``."""
        raise NotImplementedError

    def cast(self, expr: Expr, declared: Field[Any]) -> Expr:
        """A stored value as something that compares and sorts by its type."""
        return expr

    def value(self, declared: Field[Any], value: Any) -> Expr:
        """A filter value, comparable with ``cast(scalar(name))``."""
        return self.bind(declared, declared.to_json(value))

    def bind(self, declared: Field[Any], value: Any) -> Expr:
        """A stored (JSON) value, comparable with ``cast(scalar(name))``: a
        cursor's sort value, or an encoded filter value."""
        if declared.type_name in NUMERIC:
            # Through text, so decimals keep their precision.
            return sa.cast(sa.literal(str(value), sa.Text()), self.number_type())
        if declared.type_name == "boolean":
            return sa.literal(bool(value), sa.Boolean())
        return sa.literal(value if isinstance(value, str) else str(value), sa.Text())

    def equals(self, index: type["Index"], name: str, value: Any) -> Condition | None:
        """A faster equality condition, if the dialect has one."""
        return None

    def has_value(self, name: str, is_list: bool) -> Condition:
        raise NotImplementedError

    def starts_with(self, expr: Expr, prefix: str) -> Condition:
        raise NotImplementedError

    def coordinates(self, name: str) -> tuple[Expr, Expr]:
        """A geo field's latitude and longitude as numbers (null when missing)."""
        raise NotImplementedError

    def distance_km(self, name: str, lat: float, lon: float) -> Expr:
        """Great-circle distance from a geo field to a point."""
        raise NotImplementedError

    def within(self, node: GeoDistance) -> Condition:
        return self.distance_km(node.field, node.lat, node.lon) <= node.km

    def compile_text(
        self, index: type["Index"], node: Node, candidates: Condition
    ) -> tuple[TextPart, sa.FromClause]:
        """The text query, and the FROM clause it needs (``table`` plus joins)."""
        raise NotImplementedError

    def null_score(self) -> Expr:
        return sa.null()

    def before_search(self, spec: "SearchSpec") -> None:
        """Runs in the search's transaction, before its queries (e.g. ``SET LOCAL``)."""

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        """Upsert ``docs`` under storage name ``name`` (an index or its staging)."""
        raise NotImplementedError

    def remove_all(self, name: str) -> int:
        raise NotImplementedError

    def remove(self, name: str, ids: list[str]) -> int:
        """Delete documents ``ids`` stored under ``name`` (an index or its staging)."""
        raise NotImplementedError

    def _live_target(self, index: type["Index"]) -> str:
        return index._meta.name

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        # The first rebuild on a fresh database looks before any table exists.
        self.setup(index)
        staging = staging_name(index)
        table = self.table
        marker = self.run(
            sa.select(table.c.doc_id).where(
                table.c.index_name == staging, table.c.doc_id == REBUILDING
            )
        )
        return staging if marker else None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return WriteResult(self.alias, self.write(target, index, docs))

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return WriteResult(self.alias, self.remove(target, ids))

    def replace(self, name: str, staging: str) -> None:
        """Drop ``name``'s rows and rename ``staging``'s to it, in one transaction."""
        raise NotImplementedError

    def histogram_bucket(
        self, declared: Field[Any], facet: HistogramFacet, v: Expr
    ) -> Expr:
        raise NotImplementedError

    def bucket_value(
        self, declared: Field[Any], facet: HistogramFacet, value: Any
    ) -> Any:
        """A numeric histogram bucket's key as the field's type; dialects
        handle calendar intervals."""
        if declared.type_name == "integer" and float(facet.interval).is_integer():
            return int(value)
        return (
            declared.decode(value) if declared.type_name == "decimal" else float(value)
        )

    def decode_data(self, data: Any) -> dict[str, Any]:
        return json.loads(data) if isinstance(data, str | bytes) else dict(data)

    def _clear(self, index: type["Index"]) -> WriteResult:
        return WriteResult(self.alias, self.remove_all(index._meta.name))

    def _start_rebuild(self, index: type["Index"]) -> Rebuild[Any]:
        return StagedRebuild(self, index)

    def request(self, index: type["Index"], spec: "SearchSpec") -> dict[str, Any]:
        """The SQL a spec becomes, for the console's search preview."""
        statement, _, _, _, _ = self._statements(index, spec)
        compiled = statement.compile(
            dialect=self.connection.dialect,
            compile_kwargs={"render_postcompile": True},
        )
        return {"sql": str(compiled), "params": compiled.params}

    def _statements(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> tuple[
        sa.Select[Any],
        sa.Select[Any],
        SqlRequest,
        list[Condition],
        dict[str, Condition],
    ]:
        """The hits and count queries, the request hooks saw, and the
        conditions facets start from (``base``, plus ``selections`` by field).

        A cursor only skips hits: the total and the facets count every match,
        on every page.
        """
        table = self.table
        filters = FilterCompiler(self, index)
        scope = [
            table.c.index_name == index._meta.name,
            *(filters.compile(node) for node in spec.filters),
        ]
        text: TextPart | None = None
        source: sa.FromClause = table
        if spec.query is not None:
            text, source = self.compile_text(index, spec.query, sa.and_(*scope))
        base = [scope[0], *([text.condition] if text is not None else []), *scope[1:]]
        selections = {
            facet.field: filters.compile(AnyOf(facet.field, facet.selected))
            for facet in spec.facets
            if isinstance(facet, TermsFacet) and facet.selected
        }
        score = self.score(index, spec, text)
        keys = self.sort_keys(index, spec, score)
        where = [*base, *selections.values()]
        if spec.collapse is not None:
            where.append(self._collapsed(spec.collapse, source, where, keys))
        paging = after_clause(keys, spec.after) if spec.after is not None else None
        if paging is not None:
            where.append(paging)
        request = SqlRequest(
            table=table,
            source=source,
            where=list(where),  # a copy, to tell what hooks add
            order_by=order_clause(keys),
            score=score if score is not None else self.null_score(),
            limit=spec.page_size,
            offset=0 if spec.after is not None else (spec.page - 1) * spec.page_size,
        )
        for hook in spec.native:
            request = hook(request) or request
        # Conditions hooks added narrow the facets too, like the hits.
        base = [
            *base,
            *(c for c in request.where if not any(c is w for w in where)),
        ]
        highlighter = text.highlight if text is not None else None
        headlines = (
            [
                highlighter(name).label(f"highlight_{n}")
                for n, name in enumerate(spec.highlight)
            ]
            if highlighter is not None
            else []
        )
        statement = (
            sa.select(
                table.c.doc_id,
                table.c.data,
                request.score.label("score"),
                *headlines,
                *(key.expr.label(f"key_{n}") for n, key in enumerate(keys)),
            )
            .select_from(request.source)
            .where(*request.where)
            .order_by(*request.order_by)
            .limit(request.limit)
            .offset(request.offset)
        )
        request.extra["headlines"] = len(headlines)
        count = (
            sa.select(sa.func.count())
            .select_from(request.source)
            .where(*(c for c in request.where if c is not paging))
        )
        return statement, count, request, base, selections

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        statement, count, request, base, selections = self._statements(index, spec)
        with self.connection.atomic():
            self.before_search(spec)
            total = self.run(count)[0][0]
            rows = self.run(statement)
            facets = {
                facet.field: self._facet(index, facet, request.source, base, selections)
                for facet in spec.facets
            }
        headlines = request.extra["headlines"]
        hits = []
        typed = highlight.Typed.of(spec.query)
        for doc_id, data, score, *rest in rows:
            marked, key_values = rest[:headlines], rest[headlines:]
            highlights = {
                name: highlight.fragments(fragment, spec.snippets, typed)
                for name, fragment in zip(spec.highlight, marked, strict=False)
                if highlight.has_match(fragment)
            }
            hits.append(
                Hit(
                    id=doc_id,
                    doc=index.from_document(
                        Document(doc_id, index.from_json(self.decode_data(data)))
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

    def _collapsed(
        self,
        field: str,
        source: sa.FromClause,
        where: list[Condition],
        keys: list[SortKey],
    ) -> Condition:
        """Only each group's first row in the search's order (one hit per value).

        A window function ranks the rows per value of ``field``; rows without
        a value are groups of their own.
        """
        table = self.table
        group = sa.func.coalesce(self.scalar(field), table.c.doc_id)
        ranked = (
            sa.select(
                table.c.doc_id,
                sa.func.row_number()
                .over(partition_by=group, order_by=order_clause(keys))
                .label("place"),
            )
            .select_from(source)
            .where(*where)
            .subquery("collapsed")
        )
        return table.c.doc_id.in_(sa.select(ranked.c.doc_id).where(ranked.c.place == 1))

    def score(
        self, index: type["Index"], spec: "SearchSpec", text: TextPart | None
    ) -> Expr | None:
        """The relevance score, times any boosts; None without text or boosts."""
        if not spec.boosts:
            return text.rank if text is not None else None
        pins, query = ranking.without_pins(spec.query)
        score: Expr = (
            sa.cast(sa.literal(1.0), sa.Float())
            if text is None or ranking.unscored(query)
            else text.rank
        )
        if values := ranking.by_value(spec.boosts):
            score = score * (
                sa.literal(1.0)
                + sum(
                    (
                        sa.func.coalesce(self.boost_factor(index, boost), 0.0)
                        for boost in values
                    ),
                    start=sa.literal(0.0),
                )
            )
        filters = FilterCompiler(self, index)
        factors: list[Expr] = [
            sa.cast(
                sa.case(
                    (filters.compile(boost.condition), sa.literal(boost.factor)),
                    else_=sa.literal(1.0),
                ),
                sa.Float(),
            )
            for boost in ranking.by_condition(spec.boosts)
        ]
        if factors:
            factor = reduce(operator.mul, factors)
            if ranking.needs_cap(spec.boosts):
                most = sa.cast(sa.literal(ranking.MAX_MULTIPLIER), sa.Float())
                factor = sa.case((factor > most, most), else_=factor)
            score = score * factor
        if text is None or not pins:
            return score
        pinned = self.table.c.doc_id.in_(pins)
        return sa.case((pinned, text.rank), else_=score)

    def boost_factor(self, index: type["Index"], boost: ValueBoost) -> Expr:
        """``weight * f(value)`` for one boost (see ``python_sift.query.ranking``)."""
        raise NotImplementedError

    def sort_keys(
        self, index: type["Index"], spec: "SearchSpec", score: Expr | None
    ) -> list[SortKey]:
        """The ORDER BY keys, always ending in the document id so the order is total."""
        keys: list[SortKey] = []
        sorts = [(sort.field, sort.descending, sort.origin) for sort in spec.sort] or (
            [(SCORE, True, None)] if score is not None else []
        )
        for name, descending, origin in sorts:
            if origin is not None:
                keys.append(
                    SortKey(
                        self.distance_km(name, *origin),
                        descending,
                        lambda v: sa.literal(float(v), sa.Float()),
                    )
                )
                continue
            if name == SCORE:
                score_key = score if score is not None else self.null_score()
                keys.append(
                    SortKey(score_key, descending, lambda v: sa.literal(v, sa.Float()))
                )
                continue
            declared = index.get_field(name)
            keys.append(
                SortKey(
                    self.cast(self.scalar(name), declared),
                    descending,
                    lambda v, declared=declared: self.bind(declared, v),
                )
            )
        keys.append(
            SortKey(
                self.table.c.doc_id,
                False,
                lambda v: sa.literal(str(v), sa.Text()),
            )
        )
        return keys

    def _facet(
        self,
        index: type["Index"],
        facet: Facet,
        source: sa.FromClause,
        base: list[Condition],
        selections: dict[str, Condition],
    ) -> FacetResult:
        declared = index.get_field(facet.field)
        inner = declared.element
        own_excluded = isinstance(facet, TermsFacet) and facet.multi
        where = [
            *base,
            *(
                selection
                for name, selection in selections.items()
                if not (own_excluded and name == facet.field)
            ),
        ]
        table = self.table
        if isinstance(facet, ConditionsFacet):
            filters = FilterCompiler(self, index)
            counts = [
                sa.func.count(sa.case((filters.compile(condition), table.c.doc_id)))
                for condition in facet.conditions
            ]
            (row,) = self.run(sa.select(*counts).select_from(source).where(*where))
            return FacetResult(
                facet.field, tuple(Bucket(n, count) for n, count in enumerate(row))
            )
        if isinstance(declared, ListField):
            elements = self.list_values(facet.field)
            values = (
                sa.select(table.c.doc_id, elements.c.value.label("v"))
                .select_from(source)
                .join(elements, sa.true())
                .where(*where)
                .subquery("facet_values")
            )
        else:
            values = (
                sa.select(table.c.doc_id, self.scalar(facet.field).label("v"))
                .select_from(source)
                .where(*where)
                .subquery("facet_values")
            )

        if isinstance(facet, RangeFacet | StatsFacet):
            return self._range_facet(inner, facet, values)

        if isinstance(facet, HistogramFacet):
            bucket = self.histogram_bucket(inner, facet, values.c.v).label("b")
            rows = self.run(
                sa.select(bucket, sa.func.count(sa.distinct(values.c.doc_id)))
                .where(values.c.v.is_not(None))
                .group_by(bucket)
                .order_by(bucket)
            )
            return FacetResult(
                facet.field,
                tuple(
                    Bucket(self.bucket_value(inner, facet, value), count)
                    for value, count in rows
                ),
            )

        assert isinstance(facet, TermsFacet)
        count = sa.func.count(sa.distinct(values.c.doc_id)).label("n")
        terms = (
            sa.select(values.c.v, count)
            .where(values.c.v.is_not(None))
            .group_by(values.c.v)
            .order_by(count.desc(), values.c.v)
        )
        if isinstance(facet, ValuePage):
            # One aggregation, even for an absent prefix. Third-party
            # connections without a streaming cursor can still page by offset.
            if stream := getattr(self.connection, "stream", None):
                matches = []
                with stream(terms, facet.size) as rows:
                    for raw, n in rows:
                        value = inner.from_json(raw)
                        if value_matches(value, facet.prefix):
                            matches.append(Bucket(value, n))
                            if len(matches) == facet.wanted:
                                break
                return FacetResult(facet.field, tuple(matches))
            if facet.offset:
                terms = terms.offset(facet.offset)
        counts = {
            inner.from_json(value): n for value, n in self.run(terms.limit(facet.size))
        }
        missing = [value for value in facet.selected if value not in counts]
        if missing:
            encoded = [self.facet_key(inner, value) for value in missing]
            found = {
                inner.from_json(value): n
                for value, n in self.run(terms.where(values.c.v.in_(encoded)))
            }
            counts.update({value: found.get(value, 0) for value in missing})
        selected = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(Bucket(value, n, value in selected) for value, n in counts.items()),
        )

    def _range_facet(
        self, inner: Field[Any], facet: "RangeFacet | StatsFacet", values: Any
    ) -> FacetResult:
        """Range counts and min/max in one query over the facet's values."""
        v = self.cast(values.c.v, inner)
        columns: list[Any] = []
        ranges = facet.ranges if isinstance(facet, RangeFacet) else ()
        bounds_to_count = (
            facet.bounds_for(inner.type_name) if isinstance(facet, RangeFacet) else ()
        )
        for lower, upper in bounds_to_count:
            bounds = [
                *([v >= self.value(inner, lower)] if lower is not None else []),
                *([v < self.value(inner, upper)] if upper is not None else []),
            ]
            matched = sa.case((sa.and_(sa.true(), *bounds), values.c.doc_id))
            columns.append(sa.func.count(sa.distinct(matched)))
        want_stats = isinstance(facet, StatsFacet) or facet.stats
        if want_stats:
            columns += [sa.func.min(v), sa.func.max(v)]
        row = self.run(sa.select(*columns).where(values.c.v.is_not(None)))[0]
        stats = (
            Stats(self.stat_value(inner, row[-2]), self.stat_value(inner, row[-1]))
            if want_stats
            else None
        )
        return FacetResult(
            facet.field,
            tuple(Bucket(bounds, n) for bounds, n in zip(ranges, row, strict=False)),
            stats,
        )

    def stat_value(self, declared: Field[Any], value: Any) -> Any:
        if value is None:
            return None
        if declared.type_name == "integer":
            return int(value)
        if declared.type_name == "float":
            return float(value)
        if declared.type_name == "decimal":
            return Decimal(str(value))
        return declared.from_json(value)

    def facet_key(self, declared: Field[Any], value: Any) -> Any:
        """A value as the facet query returns it, to look up selected values."""
        return declared.to_json(value)
