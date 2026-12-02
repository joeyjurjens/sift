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
from collections.abc import Callable

from django.db import connections

logger = logging.getLogger(__name__)

type Changes = dict[str, str]
type Flush = Callable[[str, Changes], None]


class Throttle:
    def __init__(
        self, window: float, flush: Flush, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.window = window
        self.flush = flush
        self.clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, Changes] = {}
        self._open_until: dict[str, float] = {}
        self._timers: dict[str, threading.Timer] = {}

    def submit(self, name: str, changes: Changes) -> None:
        """Write ``changes`` to index ``name`` now, or with the window's batch."""
        with self._lock:
            now = self.clock()
            if now >= self._open_until.get(name, 0.0):
                self._open_until[name] = now + self.window
                leading = True
            else:
                self._pending.setdefault(name, {}).update(changes)
                if name not in self._timers:
                    delay = self._open_until[name] - now
                    timer = threading.Timer(delay, self._trailing, args=(name,))
                    timer.name = f"sift-throttle-{name}"
                    self._timers[name] = timer
                    timer.start()
                leading = False
        if leading:
            self.flush(name, changes)

    def _trailing(self, name: str) -> None:
        with self._lock:
            self._timers.pop(name, None)
            changes = self._pending.pop(name, {})
            if changes:
                # Writing a batch opens the next window, so a long burst keeps
                # being written once per window.
                self._open_until[name] = self.clock() + self.window
        if not changes:
            return
        try:
            self.flush(name, changes)
        except Exception:
            logger.exception("Couldn't update search index %s", name)
        finally:
            connections.close_all()  # this thread's connections only

    def drain(self) -> None:
        """Write every pending batch now (e.g. before shutting down, or in tests)."""
        with self._lock:
            timers = list(self._timers.values())
            names = list(self._timers)
        for timer in timers:
            timer.cancel()
        for name in names:
            self._trailing(name)
