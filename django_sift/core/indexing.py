"""Writing documents to every backend an index is assigned to."""

from collections.abc import Callable, Iterable, Sequence
from itertools import batched
from typing import Any

from django_sift.core.backends.base import WriteResult
from django_sift.core.backends.handler import backends
from django_sift.core.index import Index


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
    for alias in aliases:
        backends[alias].setup(index)
    results: list[WriteResult] = []
    for batch in batched(source, batch_size):
        docs = [index.prepare(obj) for obj in batch]
        results.extend(backends[alias].upsert(index, docs) for alias in aliases)
        if progress is not None:
            progress(len(docs))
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
    rebuilds = {alias: backends[alias].start_rebuild(index) for alias in aliases}
    results: list[WriteResult] = []
    try:
        for batch in batched(source, batch_size):
            docs = [index.prepare(obj) for obj in batch]
            results.extend(rebuild.upsert(docs) for rebuild in rebuilds.values())
            if progress is not None:
                progress(len(docs))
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
        backends[alias].delete(index, ids) for alias in (using or index._meta.backends)
    ]


def clear(
    index: type[Index], *, using: Sequence[str] | None = None
) -> list[WriteResult]:
    return [backends[alias].clear(index) for alias in (using or index._meta.backends)]
