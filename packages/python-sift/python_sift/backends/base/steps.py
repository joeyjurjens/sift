"""Logic written once for sync and async callers.

A step generator holds the logic: it yields each thing it waits on (an
engine call, a cache read, an embedding) and gets the outcome sent back, or
the error raised at the ``yield``. ``run()`` drives it by calling,
``arun()`` by awaiting, so the two paths differ only where they wait:

    def _count(self, index) -> Steps[int]:
        found = yield Call(lambda: self.count(index), lambda: self.acount(index))
        return found + 1

    run(self._count(index)), await arun(self._count(index))

When every step is a request to the same engine (a search's follow-up
requests: histogram buckets after the bounds, pinned documents before the
page), the generator yields the requests themselves and ``converse()`` /
``aconverse()`` send each with one sender.
"""

import asyncio
from collections.abc import Awaitable, Callable, Generator, Iterable, Iterator
from concurrent.futures import Executor
from dataclasses import dataclass, replace
from typing import Any, Protocol


class Step[T](Protocol):
    def run(self) -> T: ...

    async def arun(self) -> T: ...


@dataclass(frozen=True)
class Call[T]:
    """Work with a sync and an async form, e.g. an engine request."""

    sync: Callable[[], T]
    asynchronous: Callable[[], Awaitable[T]]

    def run(self) -> T:
        return self.sync()

    async def arun(self) -> T:
        return await self.asynchronous()


@dataclass(frozen=True)
class Offload[T]:
    """Blocking work without an async form (a Python embedder calling a
    model, preparing documents): async callers run it in a worker thread,
    or on ``executor`` when the work must stay on one thread."""

    work: Callable[[], T]
    executor: Executor | None = None

    def run(self) -> T:
        return self.work()

    async def arun(self) -> T:
        if self.executor is None:
            return await asyncio.to_thread(self.work)
        return await asyncio.get_running_loop().run_in_executor(
            self.executor, self.work
        )


type Steps[R] = Generator[Step[Any], Any, R]


def run[R](steps: Steps[R]) -> R:
    try:
        step = next(steps)
        while True:
            try:
                outcome = step.run()
            except BaseException as error:  # noqa: BLE001 - raised in the steps
                step = steps.throw(error)
            else:
                step = steps.send(outcome)
    except StopIteration as done:
        return done.value


async def arun[R](steps: Steps[R]) -> R:
    try:
        step = next(steps)
        while True:
            try:
                outcome = await step.arun()
            except BaseException as error:  # noqa: BLE001 - raised in the steps
                step = steps.throw(error)
            else:
                step = steps.send(outcome)
    except StopIteration as done:
        return done.value


@dataclass(frozen=True)
class Round:
    """Requests that one engine call answers together. ``lockstep()`` joins
    those of searches that run side by side."""

    owner: object
    """Whose requests these are: only those of one backend can be joined."""
    requests: list[Any]
    send: Callable[[list[Any]], list[Any]]
    asend: Callable[[list[Any]], Awaitable[list[Any]]]

    def run(self) -> list[Any]:
        return self.send(self.requests)

    async def arun(self) -> list[Any]:
        return await self.asend(self.requests)


@dataclass(frozen=True)
class _Failed:
    error: BaseException


@dataclass(frozen=True)
class _Together:
    """What several generators wait on, done in as few rounds as possible.
    Its outcome has one for each, or how it failed."""

    steps: tuple[Step[Any], ...]

    def _leaves(self) -> list[Step[Any]]:
        found: list[Step[Any]] = []
        for step in self.steps:
            found += step._leaves() if isinstance(step, _Together) else [step]
        return found

    def _joined(self) -> list[tuple[Step[Any], list[int], list[int]]]:
        """Each step to take, the leaves it serves and how many requests of
        a round are each one's."""
        joined: list[tuple[Step[Any], list[int], list[int]]] = []
        rounds: dict[int, int] = {}
        for n, step in enumerate(self._leaves()):
            if not isinstance(step, Round):
                joined.append((step, [n], []))
                continue
            at = rounds.setdefault(id(step.owner), len(joined))
            if at == len(joined):
                joined.append((step, [n], [len(step.requests)]))
                continue
            before, served, sizes = joined[at]
            assert isinstance(before, Round)
            whole = replace(before, requests=[*before.requests, *step.requests])
            joined[at] = (whole, [*served, n], [*sizes, len(step.requests)])
        return joined

    def _outcomes(
        self, taken: list[tuple[Step[Any], list[int], list[int]]], found: list[Any]
    ) -> list[Any]:
        leaves: dict[int, Any] = {}
        for (step, served, sizes), outcome in zip(taken, found, strict=True):
            if not isinstance(step, Round) or isinstance(outcome, _Failed):
                leaves.update(dict.fromkeys(served, outcome))
                continue
            start = 0
            for n, size in zip(served, sizes, strict=True):
                leaves[n] = outcome[start : start + size]
                start += size
        return self._nested(iter(leaves[n] for n in range(len(leaves))))

    def _nested(self, leaves: Iterator[Any]) -> list[Any]:
        return [
            step._nested(leaves) if isinstance(step, _Together) else next(leaves)
            for step in self.steps
        ]

    def run(self) -> list[Any]:
        taken = self._joined()
        found: list[Any] = []
        for step, _, _ in taken:
            try:
                found.append(step.run())
            except Exception as error:  # noqa: BLE001 - raised in the steps
                found.append(_Failed(error))
        return self._outcomes(taken, found)

    async def arun(self) -> list[Any]:
        async def outcome(step: Step[Any]) -> Any:
            try:
                return await step.arun()
            except Exception as error:  # noqa: BLE001 - raised in the steps
                return _Failed(error)

        taken = self._joined()
        found = await asyncio.gather(*(outcome(step) for step, _, _ in taken))
        return self._outcomes(taken, list(found))


def lockstep(searches: Iterable[Steps[Any]]) -> Steps[list[Any]]:
    """Run step generators side by side, and return their results. What they
    ask of one engine at the same moment goes in one request where it takes
    several; async callers wait for the rest at once."""
    running = list(searches)
    results: list[Any] = [None] * len(running)
    waiting: dict[int, Step[Any]] = {}

    def advance(n: int, resume: Callable[[], Step[Any]]) -> None:
        try:
            waiting[n] = resume()
        except StopIteration as done:
            results[n] = done.value

    try:
        for n, steps in enumerate(running):
            advance(n, lambda steps=steps: next(steps))
        while waiting:
            asked = dict(waiting)
            waiting.clear()
            if len(asked) == 1:
                ((n, step),) = asked.items()
                try:
                    outcomes = [(yield step)]
                except Exception as error:  # noqa: BLE001 - raised in the steps
                    outcomes = [_Failed(error)]
            else:
                outcomes = yield _Together(tuple(asked.values()))
            for n, outcome in zip(asked, outcomes, strict=True):
                steps = running[n]
                if isinstance(outcome, _Failed):
                    advance(n, lambda s=steps, e=outcome.error: s.throw(e))
                else:
                    advance(n, lambda s=steps, o=outcome: s.send(o))
    finally:
        for steps in running:
            steps.close()
    return results


type Exchange[Request, Response, Result] = Generator[Request, Response, Result]
"""Requests to one engine: each yielded request gets the engine's response."""


def converse[Request, Response, Result](
    exchange: Exchange[Request, Response, Result],
    send: Callable[[Request], Response],
) -> Result:
    try:
        request = next(exchange)
        while True:
            request = exchange.send(send(request))
    except StopIteration as done:
        return done.value


async def aconverse[Request, Response, Result](
    exchange: Exchange[Request, Response, Result],
    send: Callable[[Request], Awaitable[Response]],
) -> Result:
    try:
        request = next(exchange)
        while True:
            request = exchange.send(await send(request))
    except StopIteration as done:
        return done.value
