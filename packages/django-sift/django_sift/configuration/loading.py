"""Admin rows cached per process, reloaded when another process changes them.

Saving or deleting a row bumps a version key in the coordination cache
(``django_sift.coordination``) once the change is committed; every process
checks that key at most every ``CHECK_INTERVAL`` seconds and reloads when
it moved. The thread that made the change reads it at once, also before the
commit (inside ``TestCase``, an ``atomic()`` block or a view running in a
transaction). Other processes only see the change when that cache is
shared between them.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from django.core.exceptions import SynchronousOnlyOperation
from django.db import DatabaseError, connections, transaction

from django_sift.coordination import coordination_cache

CHECK_INTERVAL = 1.0
"""Seconds between checks of a loader's version key."""


class VersionedLoader[T]:
    """What ``load`` builds from the rows, kept until the version moves.

    Searches read it everywhere, also inside event loops, where Django
    refuses database access: there the rows, and a version key kept in the
    database cache, are read in a worker thread.
    While the database can't be read (before migrations, at import time,
    in tests that block it), ``empty()`` stands in and the next call tries
    again.
    """

    def __init__(
        self, version_key: str, load: Callable[[], T], empty: Callable[[], T]
    ) -> None:
        self.version_key = version_key
        self.load = load
        self.empty = empty
        self._lock = threading.Lock()
        self._loaded: T | None = None
        self._version: object = None
        self._checked_at = 0.0
        self._uncommitted = threading.local()

    def changed(self) -> None:
        """Rows changed in the current transaction. Until it ends, this
        thread reads them afresh on every ``get()`` and caches nothing, so a
        rolled-back change isn't kept. Once it commits, every process reloads."""
        self._uncommitted.transaction = _outermost_atomic()
        transaction.on_commit(self.invalidate)

    def invalidate(self) -> None:
        """Tell every process to reload; call it once the change is committed."""
        coordination_cache().set(self.version_key, time.time_ns(), None)
        self.forget()

    def forget(self) -> None:
        """Drop this process's copy, so the next read loads again."""
        self._loaded = None

    def get(self) -> T:
        changed_in = getattr(self._uncommitted, "transaction", None)
        if changed_in is not None:
            if changed_in is _outermost_atomic():
                loaded = self._load_safely()
                return self.empty() if loaded is None else loaded
            self._uncommitted.transaction = None
            self.forget()
        now = time.monotonic()
        if self._loaded is not None and now - self._checked_at < CHECK_INTERVAL:
            return self._loaded
        version = self._current_version()
        with self._lock:
            if self._loaded is None or version != self._version:
                loaded = self._load_safely()
                if loaded is None:
                    return self.empty()
                self._loaded = loaded
                self._version = version
            self._checked_at = now
            return self._loaded

    def _current_version(self) -> object:
        def read() -> object:
            return coordination_cache().get(self.version_key)

        try:
            return read()
        except SynchronousOnlyOperation:  # a cache kept in the database
            return off_the_loop(read)

    def _load_safely(self) -> T | None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            in_loop = False
        else:
            in_loop = True
        try:
            return off_the_loop(self.load) if in_loop else self.load()
        except (DatabaseError, RuntimeError, SynchronousOnlyOperation):
            # RuntimeError: e.g. test runners that block database access.
            return None


def off_the_loop[R](work: Callable[[], R]) -> R:
    """``work`` that reads the database, for sync code an event loop runs:
    in a thread of its own, whose connections go with it."""

    def closing() -> R:
        try:
            return work()
        finally:
            connections.close_all()  # this thread's connections only

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(closing).result()


def _outermost_atomic() -> object | None:
    """The transaction this thread is in, as the outermost ``atomic()`` block;
    ``None`` in autocommit."""
    blocks = transaction.get_connection().atomic_blocks
    return blocks[0] if blocks else None
