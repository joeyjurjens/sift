"""Writing documents to every backend an index is assigned to, and to each
of its partitions (``python_sift.schema.partitions``).

Each action has an async twin (``aupdate``, ``arebuild``, ...) that awaits
the backends' async writes. Documents are prepared (``get_documents()``,
``prepare_many()``) in one worker thread per call, since preparing may read
a database that belongs to the thread using it.
"""

from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from itertools import batched
from typing import Any

from python_sift.backends.base.handler import backends
from python_sift.backends.base.steps import Call, Offload, Steps, arun, run
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.schema.index import Document, Index

__all__ = [
    "Progress",
    "aclear",
    "adelete",
    "arebuild",
    "asetup",
    "aupdate",
    "clear",
    "delete",
    "rebuild",
    "setup",
    "update",
]

type Progress = Callable[[int], None]


def setup(index: type[Index], *, using: Sequence[str] | None = None) -> None:
    """Create or update storage for ``index`` (each of its partitions) on
    each backend in ``using`` or its Meta.backends."""
    run(_setup(index, _aliases(index, using)))


async def asetup(index: type[Index], *, using: Sequence[str] | None = None) -> None:
    await arun(_setup(index, _aliases(index, using)))


def update(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Progress | None = None,
) -> list[WriteResult]:
    """Prepare ``objs`` (default: ``index.get_documents()``) and upsert them.

    Writes fan out to each backend in ``using`` or the index's Meta.backends.
    ``progress`` is called with the size of each prepared batch.
    """
    return run(_update(index, objs, _aliases(index, using), batch_size, progress))


async def aupdate(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Progress | None = None,
) -> list[WriteResult]:
    with _preparing() as executor:
        return await arun(
            _update(index, objs, _aliases(index, using), batch_size, progress, executor)
        )


def rebuild(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Progress | None = None,
    force: bool = False,
) -> list[WriteResult]:
    """Replace all documents with freshly prepared ones on each backend.

    Backends with ``Feature.INDEXING_ATOMIC_REBUILD`` keep serving the old documents
    until every backend has the new set; others clear first and fill live.
    If preparing or writing fails, staged documents are discarded. A rebuild
    already running is refused (``RebuildRunning``); ``force`` discards it,
    for one that was interrupted.
    """
    return run(
        _rebuild(index, objs, _aliases(index, using), batch_size, progress, force)
    )


async def arebuild(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Progress | None = None,
    force: bool = False,
) -> list[WriteResult]:
    with _preparing() as executor:
        return await arun(
            _rebuild(
                index,
                objs,
                _aliases(index, using),
                batch_size,
                progress,
                force,
                executor,
            )
        )


def delete(
    index: type[Index], ids: Sequence[str], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return run(_delete(index, ids, _aliases(index, using)))


async def adelete(
    index: type[Index], ids: Sequence[str], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return await arun(_delete(index, ids, _aliases(index, using)))


def clear(
    index: type[Index], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return run(_clear(index, _aliases(index, using)))


async def aclear(
    index: type[Index], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return await arun(_clear(index, _aliases(index, using)))


def _aliases(index: type[Index], using: Sequence[str] | None) -> tuple[str, ...]:
    return tuple(using or index._meta.backends)


def _preparing() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="sift-prepare")


def _setup(index: type[Index], aliases: tuple[str, ...]) -> Steps[None]:
    for stored in index.partitions():
        for alias in aliases:
            backend = backends[alias]
            yield Call(lambda: backend.setup(stored), lambda: backend.asetup(stored))


def _batches(
    index: type[Index],
    objs: Iterable[Any] | None,
    batch_size: int,
    executor: Executor | None,
) -> Steps[Iterator[tuple[Any, ...]]]:
    """The objects to prepare, in batches; reading them may query a database."""
    source = yield Offload(
        lambda: iter(index.get_documents() if objs is None else objs), executor
    )
    return batched(source, batch_size)


def _prepared(
    batches: Iterator[tuple[Any, ...]],
    partitions: list[type[Index]],
    executor: Executor | None,
) -> Steps[tuple[int, dict[type[Index], list[Document]]] | None]:
    """The next batch's size and documents for each partition (each
    prepares its own, its language active); None when there are no more."""
    batch = yield Offload(lambda: next(batches, None), executor)
    if batch is None:
        return None
    docs = yield Offload(
        lambda: {
            target: target.prepare_many(batch, embed=False) for target in partitions
        },
        executor,
    )
    return len(batch), docs


def _update(
    index: type[Index],
    objs: Iterable[Any] | None,
    aliases: tuple[str, ...],
    batch_size: int,
    progress: Progress | None,
    executor: Executor | None = None,
) -> Steps[list[WriteResult]]:
    partitions = index.partitions()
    yield from _setup(index, aliases)
    batches = yield from _batches(index, objs, batch_size, executor)
    results: list[WriteResult] = []
    while (
        prepared := (yield from _prepared(batches, partitions, executor))
    ) is not None:
        size, docs = prepared
        for target, documents in docs.items():
            for alias in aliases:
                backend = backends[alias]
                results.append(
                    (
                        yield Call(
                            lambda: backend.upsert(target, documents),
                            lambda: backend.aupsert(target, documents),
                        )
                    )
                )
        if progress is not None:
            progress(size)
    return results


def _rebuild(
    index: type[Index],
    objs: Iterable[Any] | None,
    aliases: tuple[str, ...],
    batch_size: int,
    progress: Progress | None,
    force: bool,
    executor: Executor | None = None,
) -> Steps[list[WriteResult]]:
    # No setup() here: a rebuild creates its own storage, so it can also fix
    # storage that setup() would refuse to change (e.g. a changed mapping).
    partitions = index.partitions()
    rebuilds: dict[type[Index], list[Rebuild[Any]]] = {}
    results: list[WriteResult] = []
    try:
        for target in partitions:
            for alias in aliases:
                backend = backends[alias]
                started = yield Call(
                    lambda: backend.start_rebuild(target, force=force),
                    lambda: backend.astart_rebuild(target, force=force),
                )
                rebuilds.setdefault(target, []).append(started)
        batches = yield from _batches(index, objs, batch_size, executor)
        while (
            prepared := (yield from _prepared(batches, partitions, executor))
        ) is not None:
            size, docs = prepared
            for target, documents in docs.items():
                for staged in rebuilds[target]:
                    results.append(
                        (
                            yield Call(
                                lambda: staged.upsert(documents),
                                lambda: staged.aupsert(documents),
                            )
                        )
                    )
            if progress is not None:
                progress(size)
    except BaseException:
        for staged in (each for group in rebuilds.values() for each in group):
            yield Call(staged.abort, staged.aabort)
        raise
    for staged in (each for group in rebuilds.values() for each in group):
        yield Call(staged.promote, staged.apromote)
    return results


def _delete(
    index: type[Index], ids: Sequence[str], aliases: tuple[str, ...]
) -> Steps[list[WriteResult]]:
    results: list[WriteResult] = []
    for stored in index.partitions():
        for alias in aliases:
            backend = backends[alias]
            results.append(
                (
                    yield Call(
                        lambda: backend.delete(stored, ids),
                        lambda: backend.adelete(stored, ids),
                    )
                )
            )
    return results


def _clear(index: type[Index], aliases: tuple[str, ...]) -> Steps[list[WriteResult]]:
    results: list[WriteResult] = []
    for stored in index.partitions():
        for alias in aliases:
            backend = backends[alias]
            results.append(
                (
                    yield Call(
                        lambda: backend.clear(stored), lambda: backend.aclear(stored)
                    )
                )
            )
    return results
