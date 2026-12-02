"""How the SQL backends reach a database.

The backends build statements with SQLAlchemy Core and hand them to a
``SqlConnection``. ``EngineConnection`` runs them on a SQLAlchemy engine (for
Flask, FastAPI, scripts); framework integrations provide their own, e.g.
django-sift runs them on Django's connections, so search writes join the
framework's transactions.
"""

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, event
from sqlalchemy.engine.interfaces import Dialect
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

    def atomic(self) -> Any:
        """A context manager: one transaction, or a savepoint inside one."""
        ...

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        """Run ``setup`` with each DB-API connection, e.g. to register functions."""
        ...


class EngineConnection:
    """Statements on a SQLAlchemy ``Engine``, each in its own transaction unless
    inside ``atomic()``."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.dialect = engine.dialect
        self._current: ContextVar[Connection | None] = ContextVar(
            f"sift-sql-{id(self)}", default=None
        )

    @contextmanager
    def _connection(self) -> Generator[Connection]:
        current = self._current.get()
        if current is not None:
            yield current
            return
        with self.engine.begin() as connection:
            yield connection

    def execute(self, statement: Executable) -> Executed:
        with self._connection() as connection:
            result = connection.execute(statement)
            rows = [tuple(row) for row in result] if result.returns_rows else []
            return Executed(rows, result.rowcount)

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
        with self.engine.begin() as connection:
            token = self._current.set(connection)
            try:
                yield
            finally:
                self._current.reset(token)

    def on_connect(self, setup: Callable[[Any], None]) -> None:
        event.listen(self.engine, "connect", lambda dbapi, record: setup(dbapi))
