"""Snapshots of searches that take several: relaxed words and hybrid fusion."""

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.query.cursor import Snapshot
from python_sift.query.nodes import Pinned
from python_sift.testing import ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


def page(ids: tuple[str, ...]) -> dict[str, Any]:
    hits = [
        {"_id": key, "_score": 1.0, "_source": {}, "sort": [1.0, key]} for key in ids
    ]
    return {"hits": {"hits": hits, "total": {"value": len(ids), "relation": "eq"}}}


class Engine:
    """A default backend whose engine is a stub: ``answers`` are the ids each
    request finds (then none), or an error. Every response has a new
    point-in-time id."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answers: list[tuple[str, ...] | Exception] = []
        self.opened: list[str] = []
        self.used: list[str | None] = []
        self.closed: list[str | None] = []
        self.hang_at: int | None = None
        self.hanging = asyncio.Event()
        self.on_close: Callable[[], None] = lambda: None
        self.backend = backends["default"]
        for name, stub in {
            "open_snapshot": self.open,
            "close_snapshot": self.close,
            "search": lambda alias, body: self.answer(body),
            "asearch": lambda alias, body: self.aanswer(body),
            "_search_snapshot": self.answer,
            "_asearch_snapshot": self.aanswer,
        }.items():
            monkeypatch.setattr(self.backend, name, stub)

    def open(self, alias: str, keep_alive: str) -> str:
        self.opened.append(f"opened-{len(self.opened)}")
        return self.opened[-1]

    def close(self, snapshot: Snapshot) -> None:
        self.on_close()
        self.closed.append(snapshot.id)

    def answer(self, body: Any) -> Any:
        self.used.append(body["pit"]["id"] if "pit" in body else None)
        answer = self.answers.pop(0) if self.answers else ()
        if isinstance(answer, Exception):
            raise answer
        return {**page(answer), "pit_id": f"pit-{len(self.used)}"}

    async def aanswer(self, body: Any) -> Any:
        if len(self.used) + 1 == self.hang_at:
            self.hanging.set()
            await asyncio.Event().wait()
        return self.answer(body)


@pytest.fixture(params=["elasticsearch", "opensearch"])
def engine(request, search_backends, monkeypatch) -> Engine:
    name = {"elasticsearch": "Elasticsearch", "opensearch": "OpenSearch"}[request.param]
    path = f"python_sift.backends.{request.param}.{name}Backend"
    search_backends["default"] = {"BACKEND": path}
    backends.close_all()
    return Engine(monkeypatch)


def relaxed() -> Any:
    query = sift.Match("cosy cabin lake", operator=sift.Operator.AND, relax=True)
    return PlaceIndex.search().query(query).page(1, size=1)


def execute(mode: str, search: Any) -> Any:
    return search.execute() if mode == "sync" else asyncio.run(search.aexecute())


both_modes = pytest.mark.parametrize("mode", ["sync", "async"])


@both_modes
def test_relaxed_tries_share_one_snapshot(engine, mode) -> None:
    engine.answers = [(), (), ("1",)]
    results = execute(mode, relaxed().snapshot())
    assert [hit.id for hit in results] == ["1"]
    assert engine.opened == ["opened-0"]
    assert engine.used == ["opened-0", "pit-1", "pit-2"]
    assert results.spec.snapshot == Snapshot(id="pit-3")
    assert engine.closed == []


@both_modes
def test_relaxed_tries_without_a_snapshot_open_none(engine, mode) -> None:
    engine.answers = [(), ("1",)]
    results = execute(mode, relaxed())
    assert engine.used == [None, None]
    assert engine.opened == engine.closed == []
    assert results.spec.snapshot is None


@both_modes
def test_a_failed_try_closes_the_latest_snapshot(engine, mode) -> None:
    engine.answers = [(), (), ConnectionError("down")]
    with pytest.raises(ConnectionError, match="down"):
        execute(mode, relaxed().snapshot())
    assert engine.opened == ["opened-0"]
    assert engine.closed == ["pit-2"]


@both_modes
def test_a_failed_first_try_closes_its_snapshot_once(engine, mode) -> None:
    engine.answers = [ConnectionError("down")]
    with pytest.raises(ConnectionError, match="down"):
        execute(mode, relaxed().snapshot())
    assert engine.closed == ["opened-0"]


@both_modes
def test_a_failed_try_leaves_a_cursors_snapshot_open(engine, mode) -> None:
    engine.answers = [("1",)]
    token = relaxed().snapshot().execute().next_cursor
    engine.answers = [(), ConnectionError("down")]
    with pytest.raises(ConnectionError, match="down"):
        execute(mode, relaxed().after(token))
    assert engine.used[1:] == ["pit-1", "pit-2"]
    assert engine.opened == ["opened-0"]
    assert engine.closed == []


@both_modes
def test_a_failed_close_keeps_the_tries_error(engine, mode) -> None:
    def refuse() -> None:
        raise RuntimeError("close refused")

    engine.on_close = refuse
    engine.answers = [(), ConnectionError("down")]
    with pytest.raises(ConnectionError, match="down") as caught:
        execute(mode, relaxed().snapshot())
    assert "close refused" in caught.value.__notes__[0]


def test_cancelling_a_later_try_closes_the_snapshot(engine) -> None:
    async def check() -> None:
        engine.hang_at = 2
        task = asyncio.create_task(relaxed().snapshot().aexecute())
        await asyncio.wait_for(engine.hanging.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())
    assert engine.closed == ["pit-1"]


def test_cancelling_during_the_close_still_closes(engine) -> None:
    release = threading.Event()

    async def check() -> None:
        loop = asyncio.get_running_loop()
        closing = asyncio.Event()

        def wait() -> None:
            loop.call_soon_threadsafe(closing.set)
            assert release.wait(5)

        engine.on_close = wait
        engine.answers = [(), ConnectionError("down")]
        task = asyncio.create_task(relaxed().snapshot().aexecute())
        await asyncio.wait_for(closing.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()

    asyncio.run(check())
    assert engine.closed == ["pit-1"]


@both_modes
def test_scanning_relaxed_words_closes_the_one_snapshot(engine, mode) -> None:
    engine.answers = [(), ("1",), (), ()]

    async def collect() -> list[str]:
        return [hit.id async for hit in relaxed().ascan(size=1)]

    if mode == "sync":
        found = [hit.id for hit in relaxed().scan(size=1)]
    else:
        found = asyncio.run(collect())
    assert found == ["1"]
    assert engine.opened == ["opened-0"]
    assert engine.used == ["opened-0", *(f"pit-{n}" for n in range(1, 5))]
    assert engine.closed == ["pit-5"]


@both_modes
def test_scan_failure_is_not_masked_by_cleanup(engine, mode):
    engine.answers = [("1",), ConnectionError("page unavailable")]

    def fail():
        raise RuntimeError("close refused")

    engine.on_close = fail

    async def collect():
        return [hit.id async for hit in relaxed().ascan(size=1)]

    with pytest.raises(ConnectionError, match="page unavailable") as caught:
        if mode == "sync":
            list(relaxed().scan(size=1))
        else:
            asyncio.run(collect())
    assert "close refused" in caught.value.__notes__[0]


def fused(ratio: float = 1.0) -> Any:
    near = PlaceIndex.embedding.nearest((0, 1, 0), k=2)
    return PlaceIndex.search().hybrid("cabin", near, semantic_ratio=ratio)


@both_modes
def test_fused_searches_refuse_a_snapshot_before_any_request(engine, mode) -> None:
    pinned = fused(0.5)
    pinned = pinned.query(Pinned(("1",), pinned.spec.query))
    for search in (fused(), fused(0.5), pinned):
        with pytest.raises(sift.UnsupportedFeature, match="hybrid searches over"):
            execute(mode, search.snapshot())
        with pytest.raises(sift.UnsupportedFeature, match="hybrid"):
            list(search.snapshot().scan(size=2))
    assert engine.opened == engine.used == []


def test_scanning_a_fused_search_opens_no_snapshot(engine) -> None:
    engine.answers = [("1", "2"), ("2",)]
    search = fused(0.5)
    pinned = search.query(Pinned(("1",), search.spec.query))
    assert sorted(hit.id for hit in pinned.scan(size=2)) == ["1", "2"]
    assert engine.used == [None, None]
    assert engine.opened == []
