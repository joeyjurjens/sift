"""A backend's engine clients: one sync client, made on first use, and
async clients, one per event loop (``PerLoop``)."""

from collections.abc import Awaitable, Callable

from python_sift.backends.base.loops import PerLoop


class Clients[S, A]:
    def __init__(
        self,
        make: Callable[[], S],
        amake: Callable[[], A],
        *,
        close: Callable[[S], object],
        aclose: Callable[[A], Awaitable[object]],
    ) -> None:
        self._make = make
        self._close = close
        self._aclose = aclose
        self._sync: S | None = None
        self._async: PerLoop[A] = PerLoop(amake)

    @property
    def sync(self) -> S:
        if self._sync is None:
            self._sync = self._make()
        return self._sync

    @property
    def asynchronous(self) -> A:
        """The running event loop's client."""
        return self._async.get()

    def close(self) -> None:
        self._close_sync()
        # Async clients can only be closed from their own event loop; drop
        # them so new ones bind to the next loop.
        self._async.clear()

    def _close_sync(self) -> None:
        if self._sync is not None:
            self._close(self._sync)
            self._sync = None

    async def aclose(self) -> None:
        """Close the sync client and the running loop's async client."""
        current = self._async.pop()
        self._close_sync()
        if current is not None:
            await self._aclose(current)
