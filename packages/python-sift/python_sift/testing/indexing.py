"""Writes, rebuilds and their async twins."""

import pytest

from python_sift import indexing
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.exceptions import RebuildRunning
from python_sift.query.search import Search
from python_sift.testing.base import ConformanceBase, aids, ids, requires, run_async
from python_sift.testing.documents import PLACES, ConformancePlaceIndex


class IndexingConformance(ConformanceBase):
    @pytest.mark.usefixtures("changes_places")
    def test_writes_are_visible_after_wait(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        backend.delete(index, ["1", "2"]).wait()
        assert sorted(ids(search)) == ["3", "4"]
        updated = {**PLACES[2], "price": 999}
        backend.upsert(index, [index.prepare(updated)]).wait()
        assert ids(search.filter(index.price == 999)) == ["3"]
        backend.clear(index).wait()
        assert search.execute().total == 0

    @pytest.mark.usefixtures("changes_places")
    def test_rebuild_swaps_documents_in_one_step(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare({**PLACES[0], "id": 9, "title": "New"})]).wait()
        assert search.execute().total == 4, "old documents stay searchable meanwhile"
        rebuild.promote()
        assert ids(search) == ["9"]

    @pytest.mark.usefixtures("changes_places")
    def test_writes_during_a_rebuild_survive_the_swap(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(PLACES[0]), index.prepare(PLACES[1])]).wait()
        # As another process would: find the rebuild in the backend's storage.
        backend.forget_rebuild_checks()
        backend.upsert(index, [index.prepare({**PLACES[2], "price": 95})]).wait()
        backend.forget_rebuild_checks()
        backend.delete(index, ["2"]).wait()
        rebuild.promote()
        assert sorted(ids(search)) == ["1", "3"]
        assert ids(search.filter(ConformancePlaceIndex.price == 95)) == ["3"]
        backend.forget_rebuild_checks()
        assert backend.rebuilding(index) is None

    @pytest.mark.usefixtures("changes_places")
    def test_aborted_rebuild_leaves_the_index_alone(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare({**PLACES[0], "id": 9})]).wait()
        rebuild.abort()
        assert search.execute().total == 4
        again = backend.start_rebuild(index)
        again.upsert([index.prepare(PLACES[1])]).wait()
        again.promote()
        assert ids(search) == ["2"]

    @pytest.mark.usefixtures("changes_places")
    def test_an_async_aborted_rebuild_leaves_the_index_alone(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex

        rebuild = backend.start_rebuild(index)
        document = index.prepare({**PLACES[0], "id": 9})

        async def abort() -> None:
            await rebuild.aupsert([document])
            await rebuild.aabort()

        run_async(backend, abort())
        assert search.execute().total == 4
        backend.start_rebuild(index).abort()  # refused if the first still ran

    @pytest.mark.usefixtures("changes_places")
    def test_a_second_rebuild_is_refused_while_one_runs(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex
        running = backend.start_rebuild(index)
        try:
            with pytest.raises(RebuildRunning, match="force=True"):
                backend.start_rebuild(index)
            forced = backend.start_rebuild(index, force=True)
            forced.upsert([index.prepare(PLACES[3])]).wait()
            forced.promote()
        except BaseException:
            running.abort()
            raise
        assert ids(search) == ["4"]

    @pytest.mark.usefixtures("changes_places")
    def test_async_writes_are_visible_once_awaited(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex

        async def write() -> None:
            await backend.asetup(index)
            await (await backend.adelete(index, ["1", "2"]))
            assert sorted(await aids(search)) == ["3", "4"]
            updated = {**PLACES[2], "price": 999}
            await (await backend.aupsert(index, [index.prepare(updated)]))
            assert await aids(search.filter(index.price == 999)) == ["3"]
            await (await backend.aclear(index))

        run_async(backend, write())
        assert search.execute().total == 0

    @pytest.mark.usefixtures("changes_places")
    def test_async_rebuild_keeps_writes_made_meanwhile(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.INDEXING_ATOMIC_REBUILD)
        index = ConformancePlaceIndex

        async def rebuild() -> None:
            staged = await backend.astart_rebuild(index)
            await (await staged.aupsert([index.prepare(PLACES[0])]))
            backend.forget_rebuild_checks()
            await (await backend.aupsert(index, [index.prepare(PLACES[1])]))
            found = await search.aexecute()
            assert found.total == 4, "the old documents stay meanwhile"
            await staged.apromote()

        run_async(backend, rebuild())
        assert sorted(ids(search)) == ["1", "2"]

    @pytest.mark.usefixtures("changes_places")
    def test_indexing_runs_async_too(
        self, alias: str, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        sizes: list[int] = []

        async def index_places() -> None:
            for result in await indexing.arebuild(
                index, PLACES[:3], using=[alias], batch_size=2, progress=sizes.append
            ):
                await result
            for result in await indexing.adelete(index, ["1"], using=[alias]):
                await result
            for result in await indexing.aupdate(index, PLACES[3:], using=[alias]):
                await result

        run_async(backend, index_places())
        assert sizes == [2, 1]
        assert sorted(ids(search)) == ["2", "3", "4"]
