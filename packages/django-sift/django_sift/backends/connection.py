"""Running the SQL backends' statements on Django's database connections.

The statements are built with SQLAlchemy Core and compiled to SQL with named
parameters, which Django's cursors accept; SQLAlchemy never opens a
connection of its own. So the backends use the ``DATABASES`` settings,
search writes join Django transactions (and roll back with them), queries
show up in ``connection.queries`` and the debug toolbar, and tests get
Django's test databases.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from django.db import connections, transaction

import sqlalchemy as sa
from asgiref.sync import sync_to_async
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ClauseElement
from sqlalchemy.sql.expression import Executable

from django_sift import orm
from sift.backends.base.base import Issue, Level
from sift.backends.sql.base import FilterCompiler
from sift.backends.sql.connection import Executed
from sift.exceptions import UnsupportedFeature


def dialect_for(alias: str) -> Dialect:
    connection = connections[alias]
    if connection.vendor == "postgresql":
        module = getattr(connection, "Database", None)
        if getattr(module, "__name__", "") == "psycopg2":
            return postgresql.psycopg2.dialect()
        return postgresql.psycopg.dialect()
    if connection.vendor == "sqlite":
        # Django's SQLite cursor turns %(name)s into :name itself.
        return sqlite.dialect(paramstyle="pyformat")
    raise NotImplementedError(f"No SQL dialect for Django's {connection.vendor!r}.")


class DjangoConnection:
    """A ``SqlConnection`` on the Django database ``alias``."""

    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.dialect = dialect_for(alias)
        self._setups: list[Callable[[Any], None]] = []

    def _compile(self, statement: Executable) -> tuple[str, dict[str, Any]]:
        assert isinstance(statement, ClauseElement)
        compiled = statement.compile(
            dialect=self.dialect, compile_kwargs={"render_postcompile": True}
        )
        # Always a dict, even if empty, so drivers turn SQLAlchemy's escaped
        # "%%" back into "%".
        return str(compiled), dict(compiled.params or {})

    def _cursor(self) -> Any:
        connection = connections[self.alias]
        if self._setups:
            connection.ensure_connection()
            for setup in self._setups:
                setup(connection.connection)
        return connection.cursor()

    def execute(self, statement: Executable) -> Executed:
        sql, params = self._compile(statement)
        with self._cursor() as cursor:
            cursor.execute(sql, params)
            rows = (
                [tuple(row) for row in cursor.fetchall()] if cursor.description else []
            )
            return Executed(rows, cursor.rowcount)

    def executemany(
        self, statement: Executable, rows: Sequence[Mapping[str, Any]]
    ) -> int:
        if not rows:
            return 0
        sql, defaults = self._compile(statement)
        with self._cursor() as cursor:
            cursor.executemany(sql, [{**defaults, **row} for row in rows])
        return len(rows)

    def atomic(self) -> Any:
        return transaction.atomic(using=self.alias)

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        # Django may reconnect at any time; setups are cheap, so run them
        # before each statement.
        self._setups.append(setup)


class DjangoDatabase:
    """Mixin for SQL backends: run on ``OPTIONS["database"]`` (default "default").

    They also take ``django_sift.in_queryset()`` filters, run as subqueries.
    """

    node_families = frozenset({orm.FAMILY})
    vendor: str = ""
    params: Mapping[str, Any]
    options: Mapping[str, Any]
    _connection: Any
    _execute: Callable[..., Any]

    @property
    def database(self) -> str:
        return self.options.get("database", "default")

    def make_connection(self) -> DjangoConnection:
        return DjangoConnection(self.database)

    def check(self) -> list[Issue]:
        vendor = connections[self.database].vendor
        if vendor != self.vendor:
            return [
                Issue(
                    Level.ERROR,
                    f"Database {self.database!r} is {vendor}, not {self.vendor}.",
                    hint=f"Point OPTIONS['database'] at a {self.vendor} database.",
                    id=f"django_sift.E0{10 if self.vendor == 'postgresql' else 20}",
                )
            ]
        return []

    async def _aexecute(self, index: Any, spec: Any) -> Any:
        # Django's connections belong to a thread; run on the one Django uses.
        return await sync_to_async(self._execute, thread_sensitive=True)(index, spec)

    async def asuggest(self, index: Any, text: str, fields: Any) -> Any:
        return await sync_to_async(self.suggest, thread_sensitive=True)(  # ty: ignore[missing-attribute]
            index, text, fields
        )

    def close(self) -> None:
        self._connection = None


@FilterCompiler.register(orm.InQueryset)
def _in_queryset(compiler: FilterCompiler, node: orm.InQueryset) -> Any:
    backend = compiler.backend
    database = getattr(backend, "database", None)
    if node.database != database:
        raise UnsupportedFeature(
            f"a queryset on database {node.database!r}",
            backend=backend.alias,
            hint=f"The search table is on {database!r}; use a queryset there "
            "(queryset.using(...)).",
        )
    ids = orm.as_text(node).columns(sa.column("sift_id", sa.Text()))
    return backend.table.c.doc_id.in_(ids)
