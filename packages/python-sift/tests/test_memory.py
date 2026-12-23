import datetime as dt
from dataclasses import replace

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.backends.memory import MemoryBackend
from python_sift.exceptions import UnsupportedFeature
from python_sift.testing import (
    EVENTS,
    PLACES,
    BackendConformance,
    ConformanceEventIndex,
    ConformancePlaceIndex,
)


class TestMemoryBackend(BackendConformance):
    @pytest.fixture
    def alias(self) -> str:
        return "default"

    def test_scores_are_weighted_term_counts(self, search):
        index = ConformancePlaceIndex
        results = search.query(
            "sea", fields=[index.title, index.body.boosted(10)]
        ).execute()
        assert {hit.id: hit.score for hit in results} == {
            "4": 11.0,
            "1": 10.0,
            "2": 10.0,
        }

    def test_weekly_histogram_starts_on_monday(self, search):
        index = ConformancePlaceIndex
        results = search.facet(
            index.listed.histogram(interval=sift.CalendarInterval.WEEK)
        ).execute()
        weeks = [b.value for b in results.facets[index.listed].buckets]
        assert weeks[0] == dt.date(2026, 1, 5)
        assert all(week.weekday() == 0 for week in weeks)

    def test_native_hooks_are_refused_rather_than_skipped(self, search):
        called = []
        with pytest.raises(UnsupportedFeature, match="request.hooks"):
            search.native(called.append).execute()
        assert called == []

    def test_features_read_as_plain_data(self, backend):
        features = backend.features.as_dict()
        assert features["text"]["fuzzy"] is sift.Support.NATIVE
        assert features["text"]["language"] is sift.Support.EMULATED
        assert features["text"]["stemming"] is sift.Support.EMULATED
        assert features["facet"]["disjunctive"] is sift.Support.NATIVE


class NoAtomicRebuilds(MemoryBackend):
    features = replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported - {Feature.INDEXING_ATOMIC_REBUILD},
    )


@pytest.fixture
def direct(search_backends) -> MemoryBackend:
    search_backends["direct"] = {"BACKEND": f"{__name__}.NoAtomicRebuilds"}
    backend = backends["direct"]
    assert isinstance(backend, MemoryBackend)
    backend.upsert(ConformancePlaceIndex, [ConformancePlaceIndex.prepare(PLACES[0])])
    return backend


def test_a_direct_rebuild_clears_only_once_documents_arrive(direct):
    index = ConformancePlaceIndex
    aborted = direct.start_rebuild(index)
    aborted.abort()
    assert list(direct.documents(index)) == ["1"], "nothing written, nothing lost"
    rebuild = direct.start_rebuild(index)
    rebuild.upsert([index.prepare(PLACES[1])])
    rebuild.promote()
    assert list(direct.documents(index)) == ["2"]


def test_a_failed_rebuild_discards_what_it_staged():
    index = ConformancePlaceIndex
    indexing.update(index, PLACES)

    def failing():
        yield PLACES[0]
        raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError, match="went away"):
        indexing.rebuild(index, failing(), batch_size=1)
    memory = backends["default"]
    assert isinstance(memory, MemoryBackend)
    assert sorted(memory.documents(index)) == ["1", "2", "3", "4"]
    assert memory.rebuilding(index) is None


def test_naive_and_aware_datetimes_sort_and_facet_together():
    index = ConformanceEventIndex
    naive = {"id": "naive", "starts": dt.datetime(2026, 3, 1, 9)}  # 09:00 UTC
    indexing.update(index, [*EVENTS, naive])
    ordered = index.search().order_by(index.starts.asc())
    assert [hit.id for hit in ordered.execute()] == [
        "opening",
        "naive",
        "talk",
        "party",
    ]
    first = ordered.page(1, size=2).execute()
    rest = ordered.page(1, size=2).after(first.next_cursor).execute()
    assert [hit.id for hit in rest] == ["talk", "party"]
    noon = dt.datetime(2026, 3, 1, 12)
    faceted = index.search().facet(index.starts.ranges([(None, noon)], stats=True))
    found = faceted.execute().facets[index.starts]
    assert found.buckets[0].count == 3
    assert found.stats is not None
    assert found.stats.min == dt.datetime(2026, 3, 1, 8, tzinfo=dt.UTC)
    assert found.stats.max == dt.datetime(2026, 3, 3, 1, tzinfo=dt.UTC)


class ClosingBackend(MemoryBackend):
    closed: list[str] = []

    async def aclose(self) -> None:
        type(self).closed.append(self.alias)


def test_aclose_all_closes_every_open_backend_and_forgets_it(search_backends):
    import asyncio

    search_backends["closing"] = {"BACKEND": f"{__name__}.ClosingBackend"}
    ClosingBackend.closed = []
    opened = backends["closing"]
    asyncio.run(backends.aclose_all())
    assert ClosingBackend.closed == ["closing"]
    assert backends["closing"] is not opened, "a new one opens on next use"
