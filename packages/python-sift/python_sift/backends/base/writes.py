"""What writes return, and rebuilds: documents staged to replace an index's contents."""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Generator, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Self

from python_sift.backends.base.steps import Call, Offload, Steps, arun, run

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.schema.index import Document, Index

type Waiter = Callable[[float | None], object]
type AsyncWaiter = Callable[[], Awaitable[object]]


@dataclass(frozen=True)
class WriteResult:
    """Outcome of a write.

    ``wait()`` blocks until the write is searchable; ``await result`` waits
    without blocking the event loop (bound it with ``asyncio.timeout()``).
    """

    backend: str
    count: int
    waiter: Waiter | None = None
    awaiter: AsyncWaiter | None = None
    """The async form of ``waiter``; without one, ``waiter`` runs in a worker thread."""

    def wait(self, timeout: float | None = None) -> Self:
        if self.waiter is not None:
            self.waiter(timeout)
        return self

    def __await__(self) -> Generator[Any, None, Self]:
        return self._await().__await__()

    async def _await(self) -> Self:
        if self.awaiter is not None:
            await self.awaiter()
        elif self.waiter is not None:
            await asyncio.to_thread(self.waiter, None)
        return self

    def then(self, after: Waiter, aafter: AsyncWaiter) -> Self:
        """This write, visible once it is and ``after`` has run too."""

        def wait(timeout: float | None) -> None:
            self.wait(timeout)
            after(timeout)

        async def await_() -> None:
            await self
            await aafter()

        return replace(self, waiter=wait, awaiter=await_)

    def joined(self, other: "WriteResult") -> Self:
        """This write, visible once ``other`` (the same write elsewhere) is too."""
        return self.then(other.wait, other._await)


class Rebuild[B: "BaseBackend"](ABC):
    """Documents staged to replace all of an index's contents.

    With ``Feature.INDEXING_ATOMIC_REBUILD`` searches keep seeing the old documents
    until ``promote()`` swaps the new set in at once. Engines subclass it
    and name the storage they fill in ``target``: writes to the live index
    while the rebuild runs also go there (``BaseBackend._upsert_into``), so
    they survive the swap. The async methods run the sync ones in the
    backend's ``run_blocking`` unless an engine overrides them.
    """

    backend: B
    index: type["Index"]
    target: str
    """Where the documents go (``BaseBackend._upsert_into``)."""

    @abstractmethod
    def upsert(self, docs: list["Document"]) -> WriteResult: ...

    @abstractmethod
    def promote(self) -> None: ...

    @abstractmethod
    def abort(self) -> None: ...

    async def aupsert(self, docs: list["Document"]) -> WriteResult:
        return await self.backend.run_blocking(lambda: self.upsert(docs))

    async def apromote(self) -> None:
        await self.backend.run_blocking(self.promote)

    async def aabort(self) -> None:
        await self.backend.run_blocking(self.abort)


class DirectRebuild(Rebuild["BaseBackend"]):
    """For backends without atomic rebuilds: clear, then write live.

    The index is cleared when the first documents arrive (or on ``promote()``
    when there are none), so a rebuild that fails before writing anything
    leaves it alone. One that fails later leaves only the documents written
    so far: the old ones are gone.
    """

    def __init__(self, backend: "BaseBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.target = backend._live_target(index)
        self.cleared = False
        backend.setup(index)

    def _clear_once(self) -> None:
        if not self.cleared:
            self.backend._clear(self.index).wait()
            self.cleared = True

    def upsert(self, docs: list["Document"]) -> WriteResult:
        self._clear_once()
        return self.backend._upsert(self.index, docs)

    def promote(self) -> None:
        self._clear_once()

    def abort(self) -> None:
        pass


def rebuild_marker(alias: str) -> str:
    """The alias that names a running rebuild's storage."""
    return f"{alias}--rebuilding"


class AliasRebuild[B: "BaseBackend"](Rebuild[B]):
    """For engines that serve an index through an alias: fill fresh storage,
    then point the alias at it.

    A second alias (``rebuild_marker()``) names the new storage while the
    rebuild runs, so every process finds it (``BaseBackend._find_rebuild``)
    and writes there too. Engines implement the storage hooks.
    """

    def __init__(self, backend: B, index: type["Index"], alias: str) -> None:
        self.backend = backend
        self.index = index
        self.alias = alias
        self.marker = rebuild_marker(alias)
        for stale in self.targets(self.marker):
            self.drop(stale)  # left by an interrupted rebuild
        self.target = self.create()
        self.point(self.marker, self.target)

    @abstractmethod
    def create(self) -> str:
        """Create empty storage for the index; return its name."""

    @abstractmethod
    def targets(self, alias: str) -> list[str]:
        """The storage ``alias`` points at; empty if it doesn't exist."""

    @abstractmethod
    def point(self, alias: str, target: str) -> None:
        """Point ``alias`` at ``target`` alone, in one step, creating it if needed."""

    @abstractmethod
    def unpoint(self, alias: str, target: str) -> None:
        """Remove ``alias`` from ``target``."""

    @abstractmethod
    def drop(self, target: str) -> None:
        """Delete storage, if it exists."""

    def flush(self, target: str) -> None:
        """Make everything written to ``target`` searchable, before the swap."""

    def upsert(self, docs: list["Document"]) -> WriteResult:
        return self.backend._upsert_into(self.target, self.index, docs)

    async def aupsert(self, docs: list["Document"]) -> WriteResult:
        return await self.backend._aupsert_into(self.target, self.index, docs)

    def promote(self) -> None:
        self.flush(self.target)
        previous = self.targets(self.alias)
        self.point(self.alias, self.target)
        self.unpoint(self.marker, self.target)
        for name in previous:
            if name != self.target:
                self.drop(name)

    def abort(self) -> None:
        self.unpoint(self.marker, self.target)
        self.drop(self.target)


class ManagedRebuild(Rebuild["BaseBackend"]):
    """A rebuild as backends hand it out: documents prepared for the backend
    (vector text embedded where the engine doesn't), the rebuild noted so
    this process's writes reach it at once, and cached results dropped once
    the new documents are live."""

    def __init__(self, rebuild: Rebuild[Any]) -> None:
        self.rebuild = rebuild
        self.backend = rebuild.backend
        self.index = rebuild.index
        self.target = rebuild.target

    def _upsert(self, docs: Iterable["Document"]) -> Steps[WriteResult]:
        prepared = yield Offload(lambda: self.backend.prepare_writes(self.index, docs))
        return (
            yield Call(
                lambda: self.rebuild.upsert(prepared),
                lambda: self.rebuild.aupsert(prepared),
            )
        )

    def _promote(self) -> Steps[None]:
        yield Call(self.rebuild.promote, self.rebuild.apromote)
        self.backend.note_rebuild(self.index, None)
        yield from self.backend._invalidate(self.index)

    def _abort(self) -> Steps[None]:
        yield Call(self.rebuild.abort, self.rebuild.aabort)
        self.backend.note_rebuild(self.index, None)

    def upsert(self, docs: Iterable["Document"]) -> WriteResult:
        return run(self._upsert(docs))

    async def aupsert(self, docs: Iterable["Document"]) -> WriteResult:
        return await arun(self._upsert(docs))

    def promote(self) -> None:
        run(self._promote())

    async def apromote(self) -> None:
        await arun(self._promote())

    def abort(self) -> None:
        run(self._abort())

    async def aabort(self) -> None:
        await arun(self._abort())
