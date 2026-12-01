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
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from django_sift.core.index import Index
    from django_sift.core.query.search import SearchSpec


class CacheStore(Protocol):
    def get(self, key: str) -> Any: ...

    def set(self, key: str, value: Any, timeout: float | None) -> None: ...

    async def aget(self, key: str) -> Any: ...

    async def aset(self, key: str, value: Any, timeout: float | None) -> None: ...


@dataclass
class ResultCache:
    """How one backend caches results: a store, a default timeout, a key prefix."""

    store: CacheStore
    timeout: float | None = 60
    prefix: str = "sift"

    def generation_key(self, alias: str, index: type["Index"]) -> str:
        return f"{self.prefix}:generation:{alias}:{index._meta.name}"

    def generation(self, alias: str, index: type["Index"]) -> str:
        key = self.generation_key(alias, index)
        token = self.store.get(key)
        if token is None:
            token = uuid.uuid4().hex
            self.store.set(key, token, None)
        return token

    async def ageneration(self, alias: str, index: type["Index"]) -> str:
        key = self.generation_key(alias, index)
        token = await self.store.aget(key)
        if token is None:
            token = uuid.uuid4().hex
            await self.store.aset(key, token, None)
        return token

    def invalidate(self, alias: str, index: type["Index"]) -> None:
        """Make every cached result of ``index`` on ``alias`` stale."""
        self.store.set(self.generation_key(alias, index), uuid.uuid4().hex, None)

    def key(
        self, alias: str, index: type["Index"], spec: "SearchSpec", generation: str
    ) -> str:
        # SearchSpec's repr covers exactly what decides the results; code
        # (native hooks) and cache settings are excluded from it.
        fingerprint = hashlib.sha256(repr(spec).encode()).hexdigest()
        return f"{self.prefix}:results:{alias}:{index._meta.name}:{generation}:{fingerprint}"

    def timeout_for(self, spec: "SearchSpec") -> float | None:
        return spec.cache_timeout if spec.cache_timeout is not None else self.timeout
