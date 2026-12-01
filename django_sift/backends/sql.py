"""SQL fragments shared by the database backends."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from django_sift.core.backends.base import Rebuild, WriteResult
from django_sift.core.query.cursor import InvalidCursor

if TYPE_CHECKING:
    from django_sift.core.index import Document, Index


@dataclass(frozen=True)
class Sql:
    """A SQL fragment with its parameters, so values never touch the text."""

    text: str
    params: tuple[Any, ...] = ()


TRUE = Sql("1 = 1")
FALSE = Sql("1 = 0")


def join(parts: Sequence[Sql], separator: str, *, group: bool = True) -> Sql:
    """Join fragments; ``group`` parenthesizes each one (for boolean logic)."""
    return Sql(
        separator.join(f"({part.text})" if group else part.text for part in parts),
        tuple(param for part in parts for param in part.params),
    )


class StagingStore(Protocol):
    """What a table-backed backend provides for staged rebuilds."""

    alias: str

    def setup(self, index: type["Index"]) -> None: ...

    def write(self, name: str, index: type["Index"], docs: list["Document"]) -> int: ...

    def remove_all(self, name: str) -> int: ...

    def replace(self, name: str, staging: str) -> None:
        """Atomically drop ``name``'s rows and rename ``staging``'s rows to it."""
        ...


class StagedRebuild(Rebuild):
    """Rebuild into rows under a staging name, then swap them in one transaction."""

    def __init__(self, store: StagingStore, index: type["Index"]) -> None:
        self.store = store
        self.index = index
        self.staging = f"{index._meta.name}#rebuild"
        store.setup(index)
        store.remove_all(self.staging)  # leftovers of an interrupted rebuild

    def upsert(self, docs: Iterable["Document"]) -> WriteResult:
        count = self.store.write(self.staging, self.index, list(docs))
        return WriteResult(self.store.alias, count)

    def promote(self) -> None:
        self.store.replace(self.index._meta.name, self.staging)

    def abort(self) -> None:
        self.store.remove_all(self.staging)


@dataclass(frozen=True)
class SortKey:
    """One ORDER BY key, and how to bind a cursor value to compare against it."""

    expr: Sql
    descending: bool
    bind: Callable[[Any], Sql]


def order_clause(keys: Sequence[SortKey]) -> list[Sql]:
    return [
        Sql(
            f"{key.expr.text} {'DESC' if key.descending else 'ASC'} NULLS LAST",
            key.expr.params,
        )
        for key in keys
    ]


def after_clause(keys: Sequence[SortKey], values: Sequence[Any]) -> Sql:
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
            clauses.append(join([*equal, later], " AND "))
    return join(clauses, " OR ") if clauses else FALSE


def _equal(key: SortKey, value: Any) -> Sql:
    if value is None:
        return Sql(f"{key.expr.text} IS NULL", key.expr.params)
    bound = key.bind(value)
    return Sql(f"{key.expr.text} = {bound.text}", key.expr.params + bound.params)


def _later(key: SortKey, value: Any) -> Sql | None:
    if value is None:
        return None  # nulls sort last: nothing comes after a null but more nulls
    bound = key.bind(value)
    operator = "<" if key.descending else ">"
    return Sql(
        f"{key.expr.text} {operator} {bound.text} OR {key.expr.text} IS NULL",
        key.expr.params + bound.params + key.expr.params,
    )


def cursor_values(values: Sequence[Any]) -> tuple[Any, ...]:
    """Sort values as JSON-compatible cursor data; decimals keep their precision."""
    return tuple(
        str(value) if isinstance(value, Decimal) else value for value in values
    )
