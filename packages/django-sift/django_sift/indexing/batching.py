"""Coalescing bursts of index updates without delaying isolated ones.

A leading-edge throttle per index: the first change is written immediately
and opens a window; changes arriving during the window are collected and
written together when it ends, which opens the next window. One save is
indexed right away, while a loop saving N objects costs one write plus one
batch per window instead of N writes. Because a flush re-reads objects from
the database, saving the same object many times in a window is one upsert.

Trailing batches run on a timer thread. The thread isn't a daemon, so a
short-lived process (a management command, a script) still flushes its last
batch before exiting.
"""

import logging
import threading
import time
from collections.abc import Callable, Hashable

from django.db import connections

from django_sift.indexing.settings import Changes

logger = logging.getLogger(__name__)


class Throttle[Key: Hashable]:
    """Windows are per key: an index, or an index and the database its
    changes are read back from."""

    def __init__(
        self,
        window: float,
        flush: Callable[[Key, Changes], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window = window
        self.flush = flush
        self.clock = clock
        self._lock = threading.Lock()
        self._pending: dict[Key, Changes] = {}
        self._open_until: dict[Key, float] = {}
        self._timers: dict[Key, threading.Timer] = {}

    def submit(self, key: Key, changes: Changes) -> None:
        """Write ``changes`` for ``key`` now, or with the window's batch."""
        with self._lock:
            now = self.clock()
            if now >= self._open_until.get(key, 0.0):
                self._open_until[key] = now + self.window
                leading = True
            else:
                self._pending.setdefault(key, {}).update(changes)
                if key not in self._timers:
                    delay = self._open_until[key] - now
                    timer = threading.Timer(delay, self._trailing, args=(key,))
                    timer.name = f"sift-throttle-{key}"
                    self._timers[key] = timer
                    timer.start()
                leading = False
        if leading:
            self.flush(key, changes)

    def _trailing(self, key: Key) -> None:
        with self._lock:
            self._timers.pop(key, None)
            changes = self._pending.pop(key, {})
            if changes:
                # Writing a batch opens the next window, so a long burst keeps
                # being written once per window.
                self._open_until[key] = self.clock() + self.window
        if not changes:
            return
        try:
            self.flush(key, changes)
        except Exception:
            logger.exception("Couldn't update search index %s", key)
        finally:
            connections.close_all()  # this thread's connections only

    def discard(self) -> None:
        """Drop every pending batch unwritten, and close every window (between
        tests)."""
        with self._lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
            self._pending.clear()
            self._open_until.clear()

    def drain(self) -> None:
        """Write every pending batch now (e.g. before shutting down, or in tests)."""
        with self._lock:
            timers = list(self._timers.values())
            keys = list(self._timers)
        for timer in timers:
            timer.cancel()
        for key in keys:
            self._trailing(key)
