"""Result caching for backends.

Identical searches (same index, backend and spec: text, filters, facets,
sort, page) share one cache entry, so bots hammering facet combinations hit
the cache instead of the engine. Each index has a *generation* token stored
in the cache; every write replaces it, which makes all older entries for that
index unreachable at once, across processes sharing the cache.

The store is pluggable: anything with ``get``/``set`` (and ``aget``/``aset``)
works. The Django integration adapts Django's cache framework (see
``django_sift.cache``); the core itself depends on no framework.
"""

import hashlib
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from django_sift.core.index import Index
    from django_sift.core.query.search import SearchSpec
    from django_sift.core.results import Results


class CacheStore(Protocol):
    def get(self, key: str) -> Any: ...

    def set(self, key: str, value: Any, timeout: float | None) -> None: ...

    async def aget(self, key: str) -> Any: ...

    async def aset(self, key: str, value: Any, timeout: float | None) -> None: ...


@dataclass
class ResultCache:
    """How one backend caches results.

    ``max_staleness`` (seconds) trades freshness for hit rate when writes are
    frequent: instead of every write invalidating at once, the first write
    marks the index dirty and the generation turns over once that mark is
    ``max_staleness`` old. A burst of writes then costs one invalidation per
    window, and results lag writes by at most that long. ``store_raw`` keeps
    the engine's raw response in cached results (off: it's often the largest
    part and rarely needed from a cached result).
    """

    store: CacheStore
    timeout: float | None = 60
    prefix: str = "sift"
    max_staleness: float = 0
    store_raw: bool = False
    clock: Callable[[], float] = time.time

    def generation_key(self, alias: str, index: type["Index"]) -> str:
        return f"{self.prefix}:generation:{alias}:{index._meta.name}"

    def dirty_key(self, alias: str, index: type["Index"]) -> str:
        return f"{self.prefix}:dirty:{alias}:{index._meta.name}"

    def generation(self, alias: str, index: type["Index"]) -> str:
        key = self.generation_key(alias, index)
        token = self.store.get(key)
        dirty = (
            self.store.get(self.dirty_key(alias, index)) if self.max_staleness else None
        )
        if token is None or (
            dirty is not None and self.clock() - dirty >= self.max_staleness
        ):
            token = uuid.uuid4().hex
            self.store.set(key, token, None)
            if dirty is not None:
                self.store.set(self.dirty_key(alias, index), None, None)
        return token

    async def ageneration(self, alias: str, index: type["Index"]) -> str:
        key = self.generation_key(alias, index)
        token = await self.store.aget(key)
        dirty_key = self.dirty_key(alias, index)
        dirty = await self.store.aget(dirty_key) if self.max_staleness else None
        if token is None or (
            dirty is not None and self.clock() - dirty >= self.max_staleness
        ):
            token = uuid.uuid4().hex
            await self.store.aset(key, token, None)
            if dirty is not None:
                await self.store.aset(dirty_key, None, None)
        return token

    def invalidate(self, alias: str, index: type["Index"]) -> None:
        """Make the cached results of ``index`` on ``alias`` stale.

        Immediately, or with ``max_staleness`` at the end of the window that
        the first write since the last turnover started.
        """
        if not self.max_staleness:
            self.store.set(self.generation_key(alias, index), uuid.uuid4().hex, None)
            return
        dirty_key = self.dirty_key(alias, index)
        if self.store.get(dirty_key) is None:
            self.store.set(dirty_key, self.clock(), None)

    def entry(self, results: "Results[Any]") -> "Results[Any]":
        """What gets stored for a result: without the raw response unless ``store_raw``."""
        return results if self.store_raw else replace(results, raw=None)

    def key(
        self, alias: str, index: type["Index"], spec: "SearchSpec", generation: str
    ) -> str:
        # SearchSpec's repr covers exactly what decides the results; code
        # (native hooks) and cache settings are excluded from it.
        fingerprint = hashlib.sha256(repr(spec).encode()).hexdigest()
        return f"{self.prefix}:results:{alias}:{index._meta.name}:{generation}:{fingerprint}"

    def timeout_for(self, spec: "SearchSpec") -> float | None:
        return spec.cache_timeout if spec.cache_timeout is not None else self.timeout
