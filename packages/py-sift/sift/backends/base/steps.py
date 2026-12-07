"""Logic written once for sync and async callers.

A step generator holds the logic: it yields each thing it waits on (an
engine call, a cache read, an embedding) and gets the outcome sent back, or
the error raised at the ``yield``. ``run()`` drives it by calling,
``arun()`` by awaiting, so the two paths differ only where they wait:

    def _count(self, index) -> Steps[int]:
        found = yield Call(lambda: self.count(index), lambda: self.acount(index))
        return found + 1

    run(self._count(index)), await arun(self._count(index))
"""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from concurrent.futures import Executor
from dataclasses import dataclass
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
