# Caching results

Identical searches can be served from a cache, so bots hammering facet combinations hit the cache instead of the engine. Caching is off unless a backend has a `CACHE` setting.

## Turning it on

Give a backend a `CACHE` setting:

```python
"default": {
    "BACKEND": "...",
    "CACHE": {"TIMEOUT": 60, "MAX_STALENESS": 0, "STORE_RAW": False},
}
```

Where results are stored depends on the framework:

- **Django** stores them in one of its `CACHES`, chosen with `"ALIAS"` (default `"default"`): Redis, Memcached, database, local memory.
- **Without Django,** you provide the store; see [below](#without-django).

## What's cached

- The key covers the backend, the index and the whole search: text, filters, facets and selections, sorting, page and page size. Results are cached whole (hits, totals, facets) and `results.from_cache` says where they came from.
- **Invalidation is automatic.** Every write to an index (tracked saves, `update`, `delete`, `clear`, a rebuild's swap) replaces that index's generation token, which makes all its cached results unreachable at once, across every process sharing the cache. Engines that show writes after a refresh are invalidated again once the write is visible.
- Per search: `.cache(False)` skips the cache, `.cache(timeout=300)` changes how long this one is kept. Searches with `.native()` hooks are never cached, as code can't be part of a key.
## Without Django

The core needs a store with `get`/`set` (and `aget`/`aset` for async), e.g. a thin wrapper around Redis. Give the backends handler a factory that builds a `ResultCache` from a backend's `CACHE` setting:

```python
from sift.backends.base.cache import ResultCache

sift.search_backends.cache_factory = lambda config: ResultCache(
    store=MyRedisStore(),
    timeout=config.get("TIMEOUT", 60),
    max_staleness=config.get("MAX_STALENESS", 0),
)
```

Everything below applies to both.

## How it works

**Why invalidation is per index, not per entry.** A write can change which searches a document matches (rename a product and it starts matching "lamp"), so knowing which cached entries a change affects would mean re-running every cached search against it. Instead each index has a generation token in its keys; a write swaps the token, so all of that index's entries miss at once, in O(1), across processes. Old entries are never read again and expire through `TIMEOUT`; with an LRU-evicting cache (e.g. Redis with `maxmemory-policy allkeys-lru`) they're also the first to go.

**Frequent writes.** If the index changes all day (stock levels, prices), immediate invalidation keeps emptying the cache. `"MAX_STALENESS": 30` coalesces invalidations: the first write starts a 30-second window and the generation turns over once at its end, so results lag writes by at most that long and a burst of writes costs one invalidation.

**Size.** An entry is one page of results: the hits' documents, totals and facet buckets. It doesn't depend on how many documents the index holds, only on page size, document size and facets. Measured in the demo (12 hits, 5 facets, small product documents):

| | Entry | Compressed (zlib) |
|---|---|---|
| SQLite or Elasticsearch, raw response left out (default) | 5.2 KB | 1.7 KB |
| Elasticsearch with `"STORE_RAW": True` | 9.1 KB | |

So the budget is *distinct searches × entry size*: a 50k-product shop whose visitors (and bots) produce 20,000 distinct searches an hour needs roughly 100 MB with a one-hour `TIMEOUT`, or about 35 MB with a compressing cache backend such as django-redis with zlib. Shorter timeouts and an LRU cache cap it regardless of traffic.

