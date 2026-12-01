"""SQL fragments shared by the database backends."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from django_sift.core.backends.base import Rebuild, WriteResult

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
