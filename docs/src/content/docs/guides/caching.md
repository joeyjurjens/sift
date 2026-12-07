---
title: Caching results
description: Serve repeated searches from a cache, with automatic invalidation on every write.
---

Give a backend a `CACHE` setting, and identical searches are served from Django's cache instead of the engine:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
        "OPTIONS": {"hosts": ["http://localhost:9200"]},
        "CACHE": {"TIMEOUT": 60},
    },
}
```

Caching is off until a backend has `CACHE`. It helps most when bots and crawlers hit the same facet combinations again and again.

## What's cached

- **The key** covers the backend, the index and the whole search: text, filters, facets and selections, sorting, page and page size. Results are cached whole. `results.from_cache` says whether they came from the cache.
- **Invalidation is automatic.** Every write to an index (a tracked save, `update`, `delete`, `clear`, a rebuild's swap) makes all of that index's cached results unreachable at once, in every process sharing the cache. On engines where writes become visible after a refresh, results are invalidated again once the write is visible.
- **Per search:** `.cache(False)` skips the cache. `.cache(timeout=300)` keeps this search longer.
- **Never cached:** searches with `.native()` hooks, since code can't be part of a key, and searches filtered with `sift.in_queryset()` on a search engine, since the queryset is read each time.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The Django `CACHES` entry to use |
| `TIMEOUT` | `60` | Seconds a result is kept |
| `KEY_PREFIX` | `"sift"` | Prefix for cache keys |
| `MAX_STALENESS` | `0` | Above 0: group invalidations into windows of this many seconds |
| `STORE_RAW` | `False` | Also cache the engine's raw response (`results.raw`) |

### Indexes that change all day

If stock or prices change constantly, every write empties the index's cache. `"MAX_STALENESS": 30` groups invalidations: the first write starts a 30-second window, and the cache turns over once at its end. Results then lag writes by at most 30 seconds, and a burst of writes costs one invalidation.

## How big it gets

An entry is one page of results: the hits' documents, totals and facet counts. Its size depends on page size and document size, not on how many documents the index holds. A page of 12 small product documents with 5 facets is about 5 KB, or under 2 KB compressed.

So plan for *distinct searches × entry size*. 20,000 distinct searches an hour with a one-hour `TIMEOUT` is roughly 100 MB, or about 35 MB with a compressing cache backend. Use an LRU-evicting cache (Redis with `maxmemory-policy allkeys-lru`) to cap it: invalidated entries are never read again and are the first to go.

## Without Django

Provide a store with `get` and `set` (and `aget` and `aset` for async), and tell sift how to build a cache from a backend's `CACHE` setting:

```python
from python_sift.backends.base.cache import ResultCache

sift.search_backends.cache_factory = lambda config: ResultCache(
    store=MyRedisStore(),
    timeout=config.get("TIMEOUT", 60),
    max_staleness=config.get("MAX_STALENESS", 0),
)
```

## Next

- [Keeping indexes in sync](keeping-in-sync.md)
- [Security and limits](security.md)
- [Settings reference](../reference/settings.md)
