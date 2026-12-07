from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.base.steps import run
from python_sift.testing import ConformancePlaceIndex


class DictStore:
    """The smallest store: values kept as they are, timeouts ignored."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, value: Any, timeout: float | None) -> None:
        self.data[key] = value

    async def aget(self, key: str) -> Any:
        return self.get(key)

    async def aset(self, key: str, value: Any, timeout: float | None) -> None:
        self.set(key, value, timeout)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def generation(cache: sift.ResultCache) -> str:
    return run(cache.generation("default", ConformancePlaceIndex))


def invalidate(cache: sift.ResultCache) -> None:
    run(cache.invalidate("default", ConformancePlaceIndex))


def test_from_config_reads_the_cache_setting():
    store = DictStore()
    cache = sift.ResultCache.from_config(
        {"TIMEOUT": None, "KEY_PREFIX": "site", "MAX_STALENESS": 30, "STORE_RAW": True},
        store=store,
    )
    assert cache == sift.ResultCache(
        store=store, timeout=None, prefix="site", max_staleness=30, store_raw=True
    )
    defaults = sift.ResultCache.from_config({}, store=store)
    assert (defaults.timeout, defaults.prefix, defaults.max_staleness) == (
        60,
        "sift",
        0,
    )
    assert not defaults.store_raw


def test_an_invalidation_turns_the_generation_over_at_once():
    cache = sift.ResultCache(store=DictStore())
    first = generation(cache)
    assert generation(cache) == first, "the same until something is written"
    invalidate(cache)
    assert generation(cache) != first


def test_max_staleness_coalesces_invalidations_into_one_per_window(clock):
    cache = sift.ResultCache(store=DictStore(), max_staleness=30, clock=clock)
    first = generation(cache)
    invalidate(cache)
    clock.now += 20
    invalidate(cache)  # the window the first write opened still runs
    assert generation(cache) == first
    clock.now += 10
    second = generation(cache)
    assert second != first, "turned over once the window ended"
    clock.now += 100
    assert generation(cache) == second, "no writes since, no turnover"


def test_a_search_can_keep_its_results_longer_than_the_default():
    cache = sift.ResultCache(store=DictStore(), timeout=60)
    search = ConformancePlaceIndex.search()
    assert cache.timeout_for(search.spec) == 60
    assert cache.timeout_for(search.cache(timeout=300).spec) == 300
