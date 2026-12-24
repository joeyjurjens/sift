"""How the SQL backends reach a database.

The backends build statements with SQLAlchemy Core and hand them to a
``SqlConnection``. ``EngineConnection`` runs them on a SQLAlchemy engine (for
Flask, FastAPI, scripts); framework integrations provide their own, e.g.
django-sift runs them on Django's connections, so search writes join the
framework's transactions.
"""

import asyncio
import threading
import weakref
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, event
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.expression import Executable


@dataclass(frozen=True)
class Executed:
    rows: list[tuple[Any, ...]]
    rowcount: int


class SqlConnection(Protocol):
    dialect: Dialect

    def execute(self, statement: Executable) -> Executed: ...

    def executemany(
        self, statement: Executable, rows: Sequence[Mapping[str, Any]]
    ) -> int:
        """Run ``statement`` once per row; rows bind its named ``bindparam()``s."""
        ...

    def atomic(self) -> AbstractContextManager[None]:
        """One transaction, or a savepoint inside one."""
        ...

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        """Run ``setup`` with each DB-API connection, e.g. to register functions."""
        ...

    async def run_async[T](self, work: Callable[[], T]) -> T:
        """Run ``work`` (sync code issuing statements) from async code, on
        connections it may use there without blocking the event loop."""
        ...


_single_connections: weakref.WeakKeyDictionary[StaticPool, threading.RLock] = (
    weakref.WeakKeyDictionary()
)


class EngineConnection:
    """Statements on a SQLAlchemy ``Engine``, each in its own transaction unless
    inside ``atomic()``."""

    def __init__(
        self,
        engine: Engine,
        async_engines: Callable[[], AsyncEngine] | None = None,
    ) -> None:
        """``async_engines`` returns the async engine for the running event
        loop (async pools belong to their loop), for ``run_async``."""
        self.engine = engine
        self.async_engines = async_engines
        self.dialect = engine.dialect
        # A StaticPool hands concurrent workers the very same DB-API connection.
        # SQLite callbacks can deadlock against the GIL if two workers enter it.
        self._guard = (
            _single_connections.setdefault(engine.pool, threading.RLock())
            if isinstance(engine.pool, StaticPool)
            else nullcontext()
        )
        self._setups: list[Callable[[Any], None]] = []
        self._prepared: weakref.WeakSet[AsyncEngine] = weakref.WeakSet()
        self._current: ContextVar[Connection | None] = ContextVar(
            f"sift-sql-{id(self)}", default=None
        )

    @contextmanager
    def _connection(self) -> Generator[Connection]:
        current = self._current.get()
        if current is not None:
            yield current
            return
        with self._guard, self.engine.begin() as connection:
            yield connection

    def execute(self, statement: Executable) -> Executed:
        with self._connection() as connection:
            result = connection.execute(statement)
            rows = [tuple(row) for row in result] if result.returns_rows else []
            return Executed(rows, result.rowcount)

    @contextmanager
    def stream(
        self, statement: Executable, batch: int
    ) -> Generator[Iterator[tuple[Any, ...]]]:
        with self._connection() as connection:
            # PostgreSQL requires a transaction for a server-side cursor.
            buffered = self.dialect.name == "postgresql" and getattr(
                connection.connection.driver_connection, "autocommit", False
            )
            options = {} if buffered else {"yield_per": batch}
            with connection.execute(statement, execution_options=options) as rows:
                yield (tuple(row) for row in rows)

    def executemany(
        self, statement: Executable, rows: Sequence[Mapping[str, Any]]
    ) -> int:
        if not rows:
            return 0
        with self._connection() as connection:
            connection.execute(statement, [dict(row) for row in rows])
        return len(rows)

    @contextmanager
    def atomic(self) -> Generator[None]:
        current = self._current.get()
        if current is not None:
            with current.begin_nested():
                yield
            return
        with self._connection() as connection:
            token = self._current.set(connection)
            try:
                yield
            finally:
                self._current.reset(token)

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        self._setups.append(setup)
        event.listen(self.engine, "connect", lambda dbapi, record: setup(dbapi))

    def _async_engine(self) -> AsyncEngine:
        assert self.async_engines is not None
        engine = self.async_engines()
        if engine not in self._prepared:
            for setup in self._setups:
                event.listen(
                    engine.sync_engine,
                    "connect",
                    lambda dbapi, record, setup=setup: setup(dbapi),
                )
            self._prepared.add(engine)
        return engine

    async def run_async[T](self, work: Callable[[], T]) -> T:
        """On the async engine if there is one, else in a worker thread.

        SQLAlchemy's ``run_sync`` runs ``work`` in a greenlet on an async
        connection, so its statements don't block the event loop.
        """
        if self.async_engines is None:
            return await asyncio.to_thread(work)

        def bound(connection: Connection) -> T:
            token = self._current.set(connection)
            try:
                return work()
            finally:
                self._current.reset(token)

        async with self._async_engine().begin() as connection:
            return await connection.run_sync(bound)
