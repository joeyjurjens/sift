"""Pausing change tracking, so a bulk import or a data migration can save
many objects and index them once at the end, in batches.

The pause is a context variable: it holds in the thread or async task that
entered it (and code it calls through ``sync_to_async``), not in others.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from python_sift.schema.index import Index


@dataclass(frozen=True)
class _Pause:
    everything: bool = False
    names: frozenset[str] = frozenset()

    def covers(self, name: str) -> bool:
        return self.everything or name in self.names


_pause: ContextVar[_Pause] = ContextVar("sift_indexing_pause", default=_Pause())


@contextmanager
def paused(*indexes: type[Index]) -> Generator[None]:
    """Record no changes to ``indexes``, or to every index when none are
    named, until the block ends. Saves, deletes and many-to-many changes
    made meanwhile aren't indexed, in any ``SEARCH_INDEXING`` mode: index
    them yourself afterwards, e.g. with ``indexing.update()``. Pauses nest.
    """
    outer = _pause.get()
    token = _pause.set(
        _Pause(
            everything=outer.everything or not indexes,
            names=outer.names | {index._meta.name for index in indexes},
        )
    )
    try:
        yield
    finally:
        _pause.reset(token)


def is_paused(index: type[Index]) -> bool:
    return _pause.get().covers(index._meta.name)


def everything_paused() -> bool:
    return _pause.get().everything
