"""The cache that processes share to coordinate: when the admin's settings
and rules change, every process reloads them; the outbox schedules one
flush per window; throttles count requests; analytics counts distinct
visitors. ``SEARCH_COORDINATION_CACHE`` names its entry in ``CACHES``
(``"default"`` unless set).

It has to be a cache all processes share, such as Redis, Memcached or the
database cache. Django's default local-memory cache is per process: with
several workers, a change made in the console reaches only the worker that
saved it. A dummy cache keeps nothing, so other processes never reload.
"""

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.core.cache.backends.dummy import DummyCache
from django.core.cache.backends.locmem import LocMemCache


def cache_alias() -> str:
    return getattr(settings, "SEARCH_COORDINATION_CACHE", None) or "default"


def coordination_cache() -> BaseCache:
    return caches[cache_alias()]


def shared(alias: str) -> bool | None:
    """Whether the cache ``alias`` is shared between processes: False for
    a local-memory cache, None for a dummy cache (it keeps nothing), True
    for any other."""
    cache = caches[alias]
    if isinstance(cache, DummyCache):
        return None
    return not isinstance(cache, LocMemCache)
