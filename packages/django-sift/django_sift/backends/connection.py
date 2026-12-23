"""Running the SQL backends' statements on Django's database connections.

The statements are built with SQLAlchemy Core and compiled to SQL with named
parameters, which Django's cursors accept; SQLAlchemy never opens a
connection of its own. So the backends use the ``DATABASES`` settings,
search writes join Django transactions (and roll back with them), queries
show up in ``connection.queries`` and the debug toolbar, and tests get
Django's test databases.
"""

import weakref
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any, ClassVar

from django.db import connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

import sqlalchemy as sa
from asgiref.sync import sync_to_async
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ClauseElement
from sqlalchemy.sql.expression import Executable

from django_sift import orm
from python_sift.backends.base.health import Issue, Level
from python_sift.backends.sql.base import FilterCompiler, SqlBackend
from python_sift.backends.sql.connection import Executed
from python_sift.exceptions import UnsupportedFeature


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
        # Per Django connection (one per thread), the DB-API connection the
        # setups last ran on: Django may reconnect at any time. Kept by
        # identity, since sqlite3 connections can't be weakly referenced.
        self._prepared: weakref.WeakKeyDictionary[BaseDatabaseWrapper, Any] = (
            weakref.WeakKeyDictionary()
        )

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
            if self._prepared.get(connection) is not connection.connection:
                for setup in self._setups:
                    setup(connection.connection)
                self._prepared[connection] = connection.connection
        return connection.cursor()

    def execute(self, statement: Executable) -> Executed:
        sql, params = self._compile(statement)
        with self._cursor() as cursor:
            cursor.execute(sql, params)
            rows = (
                [tuple(row) for row in cursor.fetchall()] if cursor.description else []
            )
            return Executed(rows, cursor.rowcount)

    @contextmanager
    def stream(
        self, statement: Executable, batch: int
    ) -> Generator[Iterator[tuple[Any, ...]]]:
        sql, params = self._compile(statement)
        db = connections[self.alias]
        # A server-side cursor keeps large PostgreSQL facets out of memory.
        with (
            self._cursor()
            if db.settings_dict.get("DISABLE_SERVER_SIDE_CURSORS")
            else db.chunked_cursor()
        ) as cursor:
            cursor.execute(sql, params)
            yield (
                tuple(row)
                for rows in iter(lambda: cursor.fetchmany(batch), [])
                for row in rows
            )

    def executemany(
        self, statement: Executable, rows: Sequence[Mapping[str, Any]]
    ) -> int:
        if not rows:
            return 0
        sql, defaults = self._compile(statement)
        with self._cursor() as cursor:
            cursor.executemany(sql, [{**defaults, **row} for row in rows])
        return len(rows)

    def atomic(self) -> AbstractContextManager[None]:
        return transaction.atomic(using=self.alias)

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        self._setups.append(setup)

    async def run_async[T](self, work: Callable[[], T]) -> T:
        # Django's connections belong to a thread; run on the one Django
        # uses, so async searches share its connection and transaction.
        return await sync_to_async(work, thread_sensitive=True)()


class DjangoDatabase(SqlBackend):
    """Base for SQL backends on ``OPTIONS["database"]`` (default "default").

    They also take ``django_sift.in_queryset()`` filters, run as subqueries.
    """

    node_families = frozenset({orm.FAMILY})
    vendor: ClassVar[str] = ""
    """Django's name for the database the backend needs."""
    check_id: ClassVar[str] = ""
    """The system check id reported when the database is another vendor's."""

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
                    id=self.check_id,
                )
            ]
        return super().check()


@FilterCompiler.register(orm.InQueryset)
def _in_queryset(compiler: FilterCompiler, node: orm.InQueryset) -> Any:
    backend = compiler.backend
    database = backend.database if isinstance(backend, DjangoDatabase) else None
    if node.database != database:
        raise UnsupportedFeature(
            f"a queryset on database {node.database!r}",
            backend=backend.alias,
            hint=f"The search table is on {database!r}; use a queryset there "
            "(queryset.using(...)).",
        )
    ids = orm.as_text(node).columns(sa.column("sift_id", sa.Text()))
    return backend.table.c.doc_id.in_(ids)
