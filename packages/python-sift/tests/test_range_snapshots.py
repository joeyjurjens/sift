"""Multi-select range counts over an engine's own snapshots."""

import asyncio
import threading
from dataclasses import replace
from typing import Any

import pytest

from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.opensearch import OpenSearchBackend
from python_sift.query.cursor import Snapshot
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex
CHEAP, DEAR = (None, 100), (100, None)
EARLY = (None, PLACES[0]["listed"])


class Engine:
    """The memory backend with snapshots of its own: every request hands out
    a new id, and request number ``fail_at`` fails."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.used: list[str | None] = []
        self.closed: list[str | None] = []
        self.fail_at: int | None = None
        self.hang_at: int | None = None
        self.hanging = asyncio.Event()
        self.backend = backends["default"]
        self._memory = self.backend._execute
        features = self.backend.features
        native = features.supported | {Feature.PAGINATION_SNAPSHOT}
        self.backend.features = replace(features, supported=native)
        monkeypatch.setattr(self.backend, "_execute", self.execute)
        monkeypatch.setattr(self.backend, "_aexecute", self.aexecute)
        monkeypatch.setattr(self.backend, "close_snapshot", self.close)

    def execute(self, index: Any, spec: Any) -> Any:
        self.used.append(spec.snapshot.id)
        request = len(self.used)
        if request == self.fail_at:
            raise ConnectionError("down")
        found = self._memory(index, spec)
        latest = replace(spec.snapshot, id=f"pit-{request}")
        return replace(found, spec=replace(spec, snapshot=latest))

    async def aexecute(self, index: Any, spec: Any) -> Any:
        if len(self.used) + 1 == self.hang_at:
            self.hanging.set()
            await asyncio.Event().wait()
        return self.execute(index, spec)

    def close(self, snapshot: Snapshot) -> None:
        self.closed.append(snapshot.id)


@pytest.fixture
def engine(monkeypatch) -> Engine:
    indexing.update(PlaceIndex, PLACES)
    return Engine(monkeypatch)


@pytest.fixture
def search() -> Any:
    """Two multi-select range facets picked: a search and two counts."""
    prices = PlaceIndex.price.ranges([CHEAP, DEAR], multi=True)
    listed = PlaceIndex.listed.ranges([EARLY, (EARLY[1], None)], multi=True)
    return (
        PlaceIndex.search()
        .order_by(PlaceIndex.price.asc())
        .page(1, size=1)
        .facet(prices.select(CHEAP, DEAR), listed.select((EARLY[1], None)))
        .snapshot()
    )


def execute(mode: str, search: Any) -> Any:
    return search.execute() if mode == "sync" else asyncio.run(search.aexecute())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_counts_pass_the_latest_snapshot_id_on(engine, search, mode) -> None:
    first = execute(mode, search)
    assert engine.used == [None, "pit-1", "pit-2"]
    assert first.spec.snapshot == Snapshot(id="pit-3")
    following = execute(mode, search.after(first.next_cursor))
    assert engine.used[3:] == ["pit-3", "pit-4", "pit-5"]
    assert following.spec.snapshot == Snapshot(id="pit-6")
    assert following.facets == first.facets
    assert engine.closed == []


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_failed_counts_close_the_latest_snapshot(engine, search, mode) -> None:
    engine.fail_at = 3
    with pytest.raises(ConnectionError, match="down"):
        execute(mode, search)
    assert engine.closed == ["pit-2"]


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_failed_counts_leave_a_cursors_snapshot_open(engine, search, mode) -> None:
    following = search.after(search.execute().next_cursor)
    engine.fail_at = len(engine.used) + 2
    with pytest.raises(ConnectionError, match="down"):
        execute(mode, following)
    assert engine.closed == []


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_close_failures_keep_the_counts_error(
    engine, search, mode, monkeypatch
) -> None:
    def refuse(snapshot: Snapshot) -> None:
        raise RuntimeError("close refused")

    monkeypatch.setattr(engine.backend, "close_snapshot", refuse)
    engine.fail_at = 2
    with pytest.raises(ConnectionError, match="down") as caught:
        execute(mode, search)
    assert "close refused" in caught.value.__notes__[0]


def test_cancelled_counts_close_the_snapshot(engine, search) -> None:
    async def check() -> None:
        engine.hang_at = 2
        task = asyncio.create_task(search.aexecute())
        await asyncio.wait_for(engine.hanging.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())
    assert engine.closed == ["pit-1"]


def test_cancelling_during_the_close_still_closes(engine, search, monkeypatch) -> None:
    release = threading.Event()

    async def check() -> None:
        loop = asyncio.get_running_loop()
        closing = asyncio.Event()

        def slow(snapshot: Snapshot) -> None:
            loop.call_soon_threadsafe(closing.set)
            assert release.wait(5)
            engine.close(snapshot)

        monkeypatch.setattr(engine.backend, "close_snapshot", slow)
        engine.fail_at = 2
        task = asyncio.create_task(search.aexecute())
        await asyncio.wait_for(closing.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()

    asyncio.run(check())
    assert engine.closed == ["pit-1"]


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("family", [ElasticsearchBackend, OpenSearchBackend])
def test_engine_requests_share_one_point_in_time(
    family, mode, search, monkeypatch
) -> None:
    backend = family("test", {})
    asked: list[Any] = []
    opened: list[str] = []

    def answer(body: Any) -> Any:
        asked.append(body["pit"]["id"])
        counted = {"buckets": {"r0": {"doc_count": 1}, "r1": {"doc_count": 2}}}
        return {
            "pit_id": f"pit-{len(asked)}",
            "hits": {"hits": [], "total": {"value": 3, "relation": "eq"}},
            "aggregations": {name: {"values": counted} for name in body["aggs"]},
        }

    async def aanswer(body: Any) -> Any:
        return answer(body)

    def open_snapshot(alias: str, keep_alive: str) -> str:
        opened.append("pit-0")
        return "pit-0"

    monkeypatch.setattr(backend, "open_snapshot", open_snapshot)
    monkeypatch.setattr(backend, "_search_snapshot", answer)
    monkeypatch.setattr(backend, "_asearch_snapshot", aanswer)
    if mode == "sync":
        results = backend.execute(PlaceIndex, search.spec)
    else:
        results = asyncio.run(backend.aexecute(PlaceIndex, search.spec))
    assert opened == ["pit-0"]
    assert asked == ["pit-0", "pit-1", "pit-2"]
    assert results.spec.snapshot == Snapshot(id="pit-3")
