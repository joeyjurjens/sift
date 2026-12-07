"""Result caching on Django's cache framework.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "...",
            "CACHE": {
                "ALIAS": "default",      # an entry in CACHES
                "TIMEOUT": 60,           # seconds a result is kept
                "KEY_PREFIX": "sift",
                "MAX_STALENESS": 0,      # >0: coalesce invalidations (seconds)
                "STORE_RAW": False,      # also cache the engine's raw response
            },
        },
    }

``ALIAS`` names an entry in ``CACHES``, so any Django cache backend works
(Redis, Memcached, database, local memory). See
``python_sift.backends.base.cache`` for how keys and invalidation work.
"""

from collections.abc import Mapping
from typing import Any

from django.core.cache import caches

from python_sift.backends.base.cache import ResultCache


class DjangoCacheStore:
    """A ``CacheStore`` backed by one of Django's configured caches."""

    def __init__(self, alias: str) -> None:
        self.alias = alias

    @property
    def cache(self) -> Any:
        return caches[self.alias]

    def get(self, key: str) -> Any:
        return self.cache.get(key)

    def set(self, key: str, value: Any, timeout: float | None) -> None:
        self.cache.set(key, value, timeout)

    async def aget(self, key: str) -> Any:
        return await self.cache.aget(key)

    async def aset(self, key: str, value: Any, timeout: float | None) -> None:
        await self.cache.aset(key, value, timeout)


def result_cache(config: Mapping[str, Any]) -> ResultCache:
    """Build a backend's ``ResultCache`` from its ``CACHE`` setting."""
    return ResultCache(
        store=DjangoCacheStore(config.get("ALIAS", "default")),
        timeout=config.get("TIMEOUT", 60),
        prefix=config.get("KEY_PREFIX", "sift"),
        max_staleness=config.get("MAX_STALENESS", 0),
        store_raw=config.get("STORE_RAW", False),
    )
