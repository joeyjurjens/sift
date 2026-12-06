"""Engine conversations written once, run blocking or awaited.

A search that needs follow-up requests (histogram buckets after the
bounds, pinned documents before the page) is a generator: it yields each
request, gets the engine's response back, and returns the results. ``run``
and ``arun`` are the only places that wait, so sync and async searches
share every step but the sending.
"""

from collections.abc import Awaitable, Callable, Generator

type Exchange[Request, Response, Result] = Generator[Request, Response, Result]


def run[Request, Response, Result](
    exchange: Exchange[Request, Response, Result],
    send: Callable[[Request], Response],
) -> Result:
    try:
        request = next(exchange)
        while True:
            request = exchange.send(send(request))
    except StopIteration as done:
        return done.value


async def arun[Request, Response, Result](
    exchange: Exchange[Request, Response, Result],
    send: Callable[[Request], Awaitable[Response]],
) -> Result:
    try:
        request = next(exchange)
        while True:
            request = exchange.send(await send(request))
    except StopIteration as done:
        return done.value
