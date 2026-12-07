import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.backends.memory import MemoryBackend
from python_sift.registry import registry
from python_sift.schema.fields import IntegerField, TextField
from python_sift.schema.index import Index

ROWS: dict[str, dict[str, Any]] = {}
"""The source "database" ArticleIndex loads from."""


class ArticleIndex(Index):
    title = TextField()
    views = IntegerField(filterable=True)

    class Meta:
        name = "test_indexing_articles"

    @classmethod
    def get_documents(cls) -> list[dict[str, Any]]:
        return list(ROWS.values())

    @classmethod
    def load_objects(cls, ids: Sequence[str]) -> list[Any]:
        return [ROWS[doc_id] for doc_id in ids if doc_id in ROWS]


class CountingSetups(MemoryBackend):
    setups = 0

    def setup(self, index: type[Index]) -> None:
        type(self).setups += 1
        super().setup(index)


@pytest.fixture(autouse=True)
def rows() -> dict[str, dict[str, Any]]:
    ROWS.clear()
    ROWS.update(
        {
            "1": {"id": 1, "title": "Harbour opens", "views": 10},
            "2": {"id": 2, "title": "Bridge closes", "views": 20},
        }
    )
    return ROWS


@pytest.fixture
def registered():
    registry.register(ArticleIndex)
    yield ArticleIndex
    registry.unregister(ArticleIndex)


def stored(alias: str = "default") -> dict[str, Any]:
    memory = backends[alias]
    assert isinstance(memory, MemoryBackend)
    return memory.documents(ArticleIndex)


def test_refresh_upserts_loaded_objects_and_deletes_the_ones_that_are_gone(rows):
    indexing.update(ArticleIndex)
    rows["1"]["views"] = 11
    del rows["2"]
    rows["3"] = {"id": 3, "title": "Ferry returns", "views": 5}
    for result in indexing.refresh(ArticleIndex, ["1", "2", "3"]):
        result.wait()
    documents = stored()
    assert sorted(documents) == ["1", "3"]
    assert documents["1"]["views"] == 11


def test_refresh_writes_to_every_backend_given(rows):
    indexing.refresh(ArticleIndex, ["1"], using=["default", "secondary"])
    assert list(stored("default")) == ["1"]
    assert list(stored("secondary")) == ["1"]


def test_refresh_takes_a_registered_index_name_for_task_queues(registered, rows):
    indexing.refresh("test_indexing_articles", ["2"])
    assert list(stored()) == ["2"]


def test_arefresh_does_the_same_awaiting_the_backends(rows):
    indexing.update(ArticleIndex)
    del rows["1"]

    async def refresh() -> None:
        for result in await indexing.arefresh(ArticleIndex, ["1", "2"]):
            await result

    asyncio.run(refresh())
    assert list(stored()) == ["2"]


def test_writes_set_an_index_up_only_once_per_backend(search_backends):
    search_backends["counting"] = {"BACKEND": f"{__name__}.CountingSetups"}
    CountingSetups.setups = 0
    indexing.update(ArticleIndex, using=["counting"])
    indexing.update(ArticleIndex, using=["counting"])
    indexing.delete(ArticleIndex, ["1"], using=["counting"])
    indexing.refresh(ArticleIndex, ["2"], using=["counting"])
    assert CountingSetups.setups == 1
    indexing.setup(ArticleIndex, using=["counting"])
    assert CountingSetups.setups == 2, "an explicit setup always applies settings"


def test_async_writes_set_an_index_up_only_once_too(search_backends):
    search_backends["counting"] = {"BACKEND": f"{__name__}.CountingSetups"}
    CountingSetups.setups = 0

    async def write() -> None:
        await indexing.aupdate(ArticleIndex, using=["counting"])
        await indexing.aupdate(ArticleIndex, using=["counting"])
        await indexing.arefresh(ArticleIndex, ["1"], using=["counting"])

    asyncio.run(write())
    assert CountingSetups.setups == 1


class StreamedIndex(Index):
    """Reads its objects through iterate_objects(), noting each call."""

    title = TextField()
    calls: list[tuple[Any, int]] = []  # noqa: RUF012 - reset by the test

    class Meta:
        name = "test_indexing_streamed"

    @classmethod
    def get_documents(cls) -> list[dict[str, Any]]:
        return list(ROWS.values())

    @classmethod
    def iterate_objects(cls, objs: Any, *, batch_size: int) -> Any:
        cls.calls.append((objs, batch_size))
        return super().iterate_objects(objs, batch_size=batch_size)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_update_and_rebuild_read_objects_through_iterate_objects(rows, asynchronous):
    StreamedIndex.calls = []
    given = list(rows.values())
    if asynchronous:
        asyncio.run(indexing.aupdate(StreamedIndex, given, batch_size=7))
        asyncio.run(indexing.arebuild(StreamedIndex, batch_size=3))
    else:
        indexing.update(StreamedIndex, given, batch_size=7)
        indexing.rebuild(StreamedIndex, batch_size=3)
    assert [size for _, size in StreamedIndex.calls] == [7, 3]
    assert StreamedIndex.calls[0][0] is given
    memory = backends["default"]
    assert isinstance(memory, MemoryBackend)
    assert sorted(memory.documents(StreamedIndex)) == ["1", "2"]
