---
title: Caching results
description: Serve repeated searches from a cache that is invalidated on every write.
---

sift can serve identical searches from a cache instead of sending them to the engine. This helps most when bots and crawlers request the same facet combinations again and again.

Caching is configured per backend and is off until a backend has a `CACHE` setting.

## Caching in Django

Add `CACHE` to a backend in `SEARCH_BACKENDS`. Results are stored in one of the caches from Django's `CACHES` setting.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
        "OPTIONS": {"hosts": ["http://localhost:9200"]},
        "CACHE": {"TIMEOUT": 60},
    },
}
```

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The entry in Django's `CACHES` to use |
| `TIMEOUT` | `60` | How many seconds a result is kept |
| `KEY_PREFIX` | `"sift"` | The prefix for cache keys |
| `MAX_STALENESS` | `0` | When above 0, invalidations are grouped into windows of this many seconds. See [Indexes that change often](#indexes-that-change-often). |
| `STORE_RAW` | `False` | Also cache the engine's raw response (`results.raw`) |

## Caching without Django

Without Django, you provide the store. A store is any object with `get(key)` and `set(key, value, timeout)` methods, plus `aget` and `aset` for async searches. These rules apply:

- Values are Python objects: `Results`, and small values for invalidation. A store that keeps bytes must pickle them.
- `get()` returns `None` for a key that is missing or has expired.
- `timeout` is in seconds and can be a float. `None` means the value doesn't expire.

This store keeps results in Redis, with the `redis` package:

```python
import pickle

import redis
import redis.asyncio


class RedisStore:
    def __init__(self, url: str) -> None:
        self.client = redis.Redis.from_url(url)
        self.async_client = redis.asyncio.Redis.from_url(url)

    def get(self, key):
        value = self.client.get(key)
        return None if value is None else pickle.loads(value)

    def set(self, key, value, timeout):
        expiry = None if timeout is None else max(1, int(timeout * 1000))
        self.client.set(key, pickle.dumps(value), px=expiry)

    async def aget(self, key):
        value = await self.async_client.get(key)
        return None if value is None else pickle.loads(value)

    async def aset(self, key, value, timeout):
        expiry = None if timeout is None else max(1, int(timeout * 1000))
        await self.async_client.set(key, pickle.dumps(value), px=expiry)
```

Unpickling runs code, so use a Redis that only your application can write to.

Then set `cache_factory` to a function that builds a `ResultCache` from a backend's `CACHE` setting. `ResultCache.from_config()` reads the same keys as Django does, except `ALIAS`. Set it before you configure the backends:

```python
import python_sift as sift

store = RedisStore("redis://localhost:6379/0")
sift.search_backends.cache_factory = lambda config: sift.ResultCache.from_config(
    config, store=store
)
sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "CACHE": {"TIMEOUT": 60},
        }
    }
)
```

A backend with a `CACHE` setting but no `cache_factory` raises `InvalidBackend`.

## What is cached

The cache key covers the backend, the index and the whole search: the text, filters, facets and selections, sorting, page and page size. Results are cached as a whole. `results.from_cache` tells you whether results came from the cache.

You can change caching for one search:

```python
ProductIndex.search("kettle").cache(False)  # skip the cache
ProductIndex.search("kettle").cache(timeout=300)  # keep this search longer
```

Some searches are never cached:

| Search | Reason |
|---|---|
| Searches with `.native()` hooks | A hook is code, which can't be part of a cache key |
| Searches over a [snapshot](searching.md#snapshots) | They read the index at a point in time, not as it is now |
| Searches filtered with `sift.in_queryset()` on a search engine (Django) | The queryset is read again for each search |

## Invalidation

Every write to an index makes all cached results for that index unreachable at once, in every process that shares the cache. Writes include a tracked save in Django, `update`, `delete`, `clear` and the swap at the end of a rebuild.

On engines where writes only become visible after a refresh, sift invalidates the results again once the write is visible.

### Indexes that change often

If stock or prices change all day, every write empties the index's cache. Set `MAX_STALENESS` to group invalidations, for example to 30 seconds. The first write then starts a 30-second window, and the cache is invalidated once at the end of it.

Results can then lag writes by at most 30 seconds, and a burst of writes costs one invalidation.

## Sizing the cache

An entry holds one page of results, with the hits' documents, the totals and the facet counts. Its size depends on the page size and the size of the documents, not on how many documents the index holds. A page of 12 small product documents with 5 facets is about 5 KB, or under 2 KB compressed.

The total size is roughly the number of distinct searches times the entry size. For example, 20,000 distinct searches an hour with a one-hour `TIMEOUT` take roughly 100 MB, or about 35 MB with a cache backend that compresses.

To cap the size, use a cache that evicts the least recently used entries, such as Redis with `maxmemory-policy allkeys-lru`. Invalidated entries are never read again, so they are the first to go.

## See also

- [Keeping indexes in sync](keeping-in-sync.md)
- [Security and limits](security.md)
- [Settings reference](../reference/settings.md)
