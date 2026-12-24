"""Writing documents to every backend an index is assigned to, and to each
of its partitions (``python_sift.schema.partitions``).

Each action has an async twin (``aupdate``, ``arebuild``, ...) that awaits
the backends' async writes. Writes set an index's storage up the first time
a backend sees it (``BaseBackend.ensure_setup()``); ``setup()`` and
``rebuild()`` apply changed settings. Documents are prepared (``get_documents()``,
``prepare_many()``) in one worker thread per call, since preparing may read
a database that belongs to the thread using it.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from itertools import batched
from typing import Any

from python_sift.backends.base.handler import backends
from python_sift.backends.base.steps import Call, Offload, Steps, arun, run
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.registry import registry
from python_sift.schema.index import Document, Index
from python_sift.stored_vectors import StoredVectors

__all__ = [
    "Progress",
    "aclear",
    "adelete",
    "arebuild",
    "arefresh",
    "asetup",
    "aupdate",
    "clear",
    "delete",
    "rebuild",
    "refresh",
    "setup",
    "update",
]

type Progress = Callable[[int], None]

MAX_REWRITES = 4
"""How often one refresh writes documents that change while it writes them."""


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


def refresh(
    index: type[Index] | str,
    ids: Sequence[str],
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    unchanged: bool = False,
) -> list[WriteResult]:
    """Bring the documents ``ids`` in line with their source objects.

    Objects ``index.load_objects()`` returns are upserted, and the ids it
    doesn't return are deleted: their objects are gone, or no longer belong
    in the index. This is what a background worker runs for objects that
    changed. ``index`` may be a registered index's name, so a task's
    arguments can be plain strings.

    ``unchanged=True`` is for objects nobody edited, whose documents get
    other values all the same (their popularity). Texts made of stored fields
    (``embed_from``) that are still what they were keep their vector instead
    of being embedded again (``python_sift.stored_vectors``), and objects that did change while
    their documents were written are written once more, so that this never
    leaves an older document in place of a newer one.
    """
    target = _index(index)
    aliases = _aliases(target, using)
    return run(_refresh(target, ids, aliases, batch_size, unchanged))


async def arefresh(
    index: type[Index] | str,
    ids: Sequence[str],
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    unchanged: bool = False,
) -> list[WriteResult]:
    target = _index(index)
    with _preparing() as executor:
        return await arun(
            _refresh(
                target, ids, _aliases(target, using), batch_size, unchanged, executor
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


def _index(index: type[Index] | str) -> type[Index]:
    return registry.get(index) if isinstance(index, str) else index


def _aliases(index: type[Index], using: Sequence[str] | None) -> tuple[str, ...]:
    return tuple(using or index._meta.backends)


def _preparing() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="sift-prepare")


def _setup(index: type[Index], aliases: tuple[str, ...]) -> Steps[None]:
    for stored in index.partitions():
        for alias in aliases:
            backend = backends[alias]
            yield Call(lambda: backend.setup(stored), lambda: backend.asetup(stored))


def _ensure_setup(index: type[Index], aliases: tuple[str, ...]) -> Steps[None]:
    for stored in index.partitions():
        for alias in aliases:
            backend = backends[alias]
            yield Call(
                lambda: backend.ensure_setup(stored),
                lambda: backend.aensure_setup(stored),
            )


def _batches(
    index: type[Index],
    objs: Iterable[Any] | None,
    batch_size: int,
    executor: Executor | None,
) -> Steps[Iterator[tuple[Any, ...]]]:
    """The objects to prepare, in batches; reading them may query a database."""
    source = yield Offload(
        lambda: index.iterate_objects(
            index.get_documents() if objs is None else objs, batch_size=batch_size
        ),
        executor,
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
    yield from _ensure_setup(index, aliases)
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


def _refresh(
    index: type[Index],
    ids: Sequence[str],
    aliases: tuple[str, ...],
    batch_size: int,
    unchanged: bool,
    executor: Executor | None = None,
) -> Steps[list[WriteResult]]:
    results: list[WriteResult] = []
    for chunk in batched(ids, batch_size):
        if unchanged:
            results += yield from _rewrite(index, chunk, aliases, executor)
            continue
        objs = yield Call(
            lambda: index.load_objects(chunk), lambda: index.aload_objects(chunk)
        )
        found = {index.get_document_id(obj) for obj in objs}
        gone = [doc_id for doc_id in chunk if doc_id not in found]
        results += yield from _write(index, objs, gone, aliases, executor)
    return results


def _rewrite(
    index: type[Index],
    ids: Sequence[str],
    aliases: tuple[str, ...],
    executor: Executor | None,
) -> Steps[list[WriteResult]]:
    """Write the documents ``ids`` until they say what their objects do: one
    saved after it was read here may have been written before this wrote."""
    yield from _ensure_setup(index, aliases)
    partitions = index.partitions()
    vectors = {target: StoredVectors(target) for target in partitions}
    written: dict[tuple[type[Index], str], Document] = {}
    removed: set[str] = set()
    results: list[WriteResult] = []
    for _ in range(MAX_REWRITES):
        objs = yield Call(
            lambda: index.load_objects(ids), lambda: index.aload_objects(ids)
        )
        docs = yield from _prepare(partitions, objs, executor)
        found = {index.get_document_id(obj) for obj in objs}
        missing = set(ids) - found
        gone = [doc_id for doc_id in ids if doc_id in missing and doc_id not in removed]
        changed = {
            target: [doc for doc in documents if written.get((target, doc.id)) != doc]
            for target, documents in docs.items()
        }
        if not gone and not any(changed.values()):
            break
        results += yield from _put(changed, gone, aliases, vectors)
        written = {
            (target, doc.id): doc
            for target, documents in docs.items()
            for doc in documents
        }
        removed = missing
    return results


def _write(
    index: type[Index],
    objs: Sequence[Any],
    gone: Sequence[str],
    aliases: tuple[str, ...],
    executor: Executor | None = None,
) -> Steps[list[WriteResult]]:
    """Upsert ``objs`` and delete the documents ``gone``, in each partition
    on each backend. Shared with django-sift's change tracking."""
    yield from _ensure_setup(index, aliases)
    docs = yield from _prepare(index.partitions(), objs, executor)
    return (yield from _put(docs, gone, aliases))


def _prepare(
    partitions: Sequence[type[Index]], objs: Sequence[Any], executor: Executor | None
) -> Steps[dict[type[Index], list[Document]]]:
    return (
        yield Offload(
            lambda: {
                target: target.prepare_many(objs, embed=False) for target in partitions
            },
            executor,
        )
    )


def _put(
    docs: Mapping[type[Index], list[Document]],
    gone: Sequence[str],
    aliases: tuple[str, ...],
    vectors: Mapping[type[Index], StoredVectors] | None = None,
) -> Steps[list[WriteResult]]:
    results: list[WriteResult] = []
    for target, documents in docs.items():
        for alias in aliases:
            backend = backends[alias]
            if documents and vectors is not None:
                results += yield from vectors[target].write(backend, documents)
            elif documents:
                results.append(
                    (
                        yield Call(
                            lambda: backend.upsert(target, documents),
                            lambda: backend.aupsert(target, documents),
                        )
                    )
                )
            if gone:
                results.append(
                    (
                        yield Call(
                            lambda: backend.delete(target, gone),
                            lambda: backend.adelete(target, gone),
                        )
                    )
                )
    return results


def _delete(
    index: type[Index], ids: Sequence[str], aliases: tuple[str, ...]
) -> Steps[list[WriteResult]]:
    yield from _ensure_setup(index, aliases)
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
