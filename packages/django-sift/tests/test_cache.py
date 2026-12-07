import asyncio

from django.core.cache import cache

import pytest

import django_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import BackendHandler
from python_sift.backends.memory import MemoryBackend
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


@pytest.fixture(autouse=True)
def cached_backend(settings, monkeypatch):
    settings.SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.memory.MemoryBackend",
            "CACHE": {"ALIAS": "default", "TIMEOUT": 300},
        }
    }
    cache.clear()
    sift.search_backends.close_all()
    calls = []
    original = MemoryBackend._execute

    def counting(self, index, spec):
        calls.append(spec)
        return original(self, index, spec)

    monkeypatch.setattr(MemoryBackend, "_execute", counting)
    indexing.update(PlaceIndex, PLACES)
    return calls


def test_identical_searches_are_served_from_the_cache(cached_backend):
    first = PlaceIndex.search("sea").filter(PlaceIndex.price > 100).execute()
    second = PlaceIndex.search("sea").filter(PlaceIndex.price > 100).execute()
    assert not first.from_cache and second.from_cache
    assert [hit.id for hit in second] == [hit.id for hit in first]
    assert len(cached_backend) == 1


def test_different_searches_get_different_entries(cached_backend):
    PlaceIndex.search("sea").execute()
    PlaceIndex.search("sea").page(2, size=1).execute()
    PlaceIndex.search("sea").facet(PlaceIndex.kind.terms()).execute()
    assert len(cached_backend) == 3


@pytest.mark.parametrize(
    "write",
    [
        lambda: indexing.update(PlaceIndex, [{**PLACES[0], "price": 1}]),
        lambda: indexing.delete(PlaceIndex, ["1"]),
        lambda: indexing.clear(PlaceIndex),
        lambda: indexing.rebuild(PlaceIndex, PLACES[:2]),
    ],
)
def test_writes_invalidate_cached_results(cached_backend, write):
    before = PlaceIndex.search().execute()
    write()
    after = PlaceIndex.search().execute()
    assert not after.from_cache
    assert len(cached_backend) == 2
    assert before.total == 4


def test_invalidating_drops_cached_results_sync_and_async(cached_backend):
    backend = sift.search_backends["default"]
    PlaceIndex.search("sea").execute()
    backend.invalidate(PlaceIndex)
    assert not PlaceIndex.search("sea").execute().from_cache
    asyncio.run(backend.ainvalidate(PlaceIndex))
    assert not PlaceIndex.search("sea").execute().from_cache
    assert PlaceIndex.search("sea").execute().from_cache


def test_cache_is_shared_across_backend_instances(cached_backend):
    PlaceIndex.search("loft").execute()
    sift.search_backends.close_all()  # a fresh backend, as in another process
    assert PlaceIndex.search("loft").execute().from_cache


def test_opting_out_and_native_hooks_skip_the_cache(cached_backend):
    for _ in range(2):
        PlaceIndex.search("sea").cache(False).execute()
    assert len(cached_backend) == 2
    # Memory refuses hooks, so ask the backend directly what it would cache.
    backend = sift.search_backends["default"]
    assert backend.cache is not None
    hooked = PlaceIndex.search("sea").native(lambda request: request)
    assert backend._cache_for(hooked.spec) is None


def test_a_search_can_set_its_own_cache_timeout(monkeypatch):
    timeouts = []
    original = cache.set

    def spy(key, value, timeout=None, **kwargs):
        timeouts.append(timeout)
        return original(key, value, timeout, **kwargs)

    monkeypatch.setattr(cache, "set", spy)
    PlaceIndex.search("sea").cache(timeout=5).execute()
    PlaceIndex.search("loft").execute()
    assert 5 in timeouts and 300 in timeouts


def test_async_searches_use_the_cache_too(cached_backend):
    async def twice():
        await PlaceIndex.search("cabin").aexecute()
        return await PlaceIndex.search("cabin").aexecute()

    assert asyncio.run(twice()).from_cache
    assert len(cached_backend) == 1


def test_cache_setting_needs_an_integration():
    handler = BackendHandler(
        {"x": {"BACKEND": "python_sift.backends.memory.MemoryBackend", "CACHE": {}}}
    )
    with pytest.raises(sift.InvalidBackend, match="no cache integration"):
        handler["x"]


def test_raw_responses_are_left_out_unless_asked(settings, cached_backend):
    first = PlaceIndex.search("sea").execute()
    assert first.raw is not None
    assert PlaceIndex.search("sea").execute().raw is None
    settings.SEARCH_BACKENDS["default"]["CACHE"]["STORE_RAW"] = True
    cache.clear()
    sift.search_backends.close_all()
    PlaceIndex.search("sea").execute()
    assert PlaceIndex.search("sea").execute().raw is not None


def test_max_staleness_coalesces_invalidations(settings, cached_backend):
    settings.SEARCH_BACKENDS["default"]["CACHE"]["MAX_STALENESS"] = 30
    sift.search_backends.close_all()
    backend = sift.search_backends["default"]
    assert backend.cache is not None
    now = [1000.0]
    backend.cache.clock = lambda: now[0]
    indexing.update(PlaceIndex, PLACES)  # a new memory backend starts empty
    now[0] += 31  # let that write's window pass

    PlaceIndex.search().execute()
    indexing.delete(PlaceIndex, ["1"])
    indexing.delete(PlaceIndex, ["2"])
    stale = PlaceIndex.search().execute()
    assert stale.from_cache and stale.total == 4  # within the window

    now[0] += 31
    fresh = PlaceIndex.search().execute()
    assert not fresh.from_cache and fresh.total == 2  # one turnover for both writes
