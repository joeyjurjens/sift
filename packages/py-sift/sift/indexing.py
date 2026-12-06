"""Writing documents to every backend an index is assigned to, and to each
of its partitions (``sift.schema.partitions``)."""

from collections.abc import Callable, Iterable, Sequence
from itertools import batched
from typing import Any

from sift.backends.base.base import WriteResult
from sift.backends.base.handler import backends
from sift.schema.index import Index


def setup(index: type[Index], *, using: Sequence[str] | None = None) -> None:
    """Create or update storage for ``index`` (each of its partitions) on
    each backend in ``using`` or its Meta.backends."""
    for stored in index.partitions():
        for alias in using or index._meta.backends:
            backends[alias].setup(stored)


def update(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Callable[[int], None] | None = None,
) -> list[WriteResult]:
    """Prepare ``objs`` (default: ``index.get_documents()``) and upsert them.

    Writes fan out to each backend in ``using`` or the index's Meta.backends.
    ``progress`` is called with the size of each prepared batch.
    """
    source = index.get_documents() if objs is None else objs
    aliases = tuple(using or index._meta.backends)
    stored = index.partitions()
    setup(index, using=aliases)
    results: list[WriteResult] = []
    for batch in batched(source, batch_size):
        # Each partition prepares its own documents (its language active).
        for target in stored:
            docs = target.prepare_many(batch, embed=False)
            results.extend(backends[alias].upsert(target, docs) for alias in aliases)
        if progress is not None:
            progress(len(batch))
    return results


def rebuild(
    index: type[Index],
    objs: Iterable[Any] | None = None,
    *,
    using: Sequence[str] | None = None,
    batch_size: int = 500,
    progress: Callable[[int], None] | None = None,
) -> list[WriteResult]:
    """Replace all documents with freshly prepared ones on each backend.

    Backends with ``Feature.ATOMIC_REBUILD`` keep serving the old documents
    until every backend has the new set; others clear first and fill live.
    If preparing or writing fails, staged documents are discarded.
    """
    source = index.get_documents() if objs is None else objs
    aliases = tuple(using or index._meta.backends)
    # No setup() here: a rebuild creates its own storage, so it can also fix
    # storage that setup() would refuse to change (e.g. a changed mapping).
    stored = index.partitions()
    rebuilds = {
        (target, alias): backends[alias].start_rebuild(target)
        for target in stored
        for alias in aliases
    }
    results: list[WriteResult] = []
    try:
        for batch in batched(source, batch_size):
            for target in stored:
                docs = target.prepare_many(batch, embed=False)
                results.extend(
                    rebuild.upsert(docs)
                    for (owner, _alias), rebuild in rebuilds.items()
                    if owner is target
                )
            if progress is not None:
                progress(len(batch))
    except BaseException:
        for rebuild in rebuilds.values():
            rebuild.abort()
        raise
    for rebuild in rebuilds.values():
        rebuild.promote()
    return results


def delete(
    index: type[Index], ids: Sequence[str], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return [
        backends[alias].delete(stored, ids)
        for stored in index.partitions()
        for alias in (using or index._meta.backends)
    ]


def clear(
    index: type[Index], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return [
        backends[alias].clear(stored)
        for stored in index.partitions()
        for alias in (using or index._meta.backends)
    ]
