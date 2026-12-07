"""Async clients, one per event loop.

An async client's connections belong to the event loop that opened them;
used from another loop (a second ``asyncio.run()``, ``async_to_sync`` in a
new thread) they fail with "Event loop is closed". Backends keep one per
running loop instead, released when the loop is gone.
"""

import asyncio
import weakref
from collections.abc import Callable


class PerLoop[T]:
    def __init__(self, factory: Callable[[], T]) -> None:
        self.factory = factory
        self._clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, T] = (
            weakref.WeakKeyDictionary()
        )

    def get(self) -> T:
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            client = self._clients[loop] = self.factory()
        return client

    def pop(self) -> T | None:
        """The running loop's client, forgotten here, if it has one."""
        return self._clients.pop(asyncio.get_running_loop(), None)

    def clear(self) -> None:
        self._clients.clear()
