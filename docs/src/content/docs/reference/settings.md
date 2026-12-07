---
title: Settings
description: The Django settings and backend options that sift reads, with their defaults.
---

This page lists the Django settings that django-sift reads, the options of each backend, and how to configure sift without Django.

## Django settings

| Setting | Purpose |
|---|---|
| [`SEARCH_BACKENDS`](#search_backends) | The backends, by alias. Required. |
| [`SEARCH_INDEXING`](#search_indexing) | How model changes are written to indexes. |
| [`SEARCH_THROTTLE`](#search_throttle) | Rate limits for search views. |
| [`SEARCH_CLIENT`](#search_client) | How visitors are told apart, for rate limits and analytics. |
| [`SEARCH_COORDINATION_CACHE`](#search_coordination_cache) | The cache that processes share to coordinate. |
| [`SEARCH_ANALYTICS`](#search_analytics) | Options of the analytics app. |
| [`SEARCH_TRANSLATIONS`](#search_translations) | Where translated values come from. |
| [`SEARCH_QUERYSET_LIMIT`](#search_queryset_limit) | The most objects `sift.in_queryset()` may send to a search engine. |

sift also uses Django's `SECRET_KEY` to sign pagination cursors.

### `SEARCH_BACKENDS`

Default: none. This setting is required.

A dictionary of backends, keyed by alias. It has the same shape as `DATABASES`. An index uses the `"default"` alias unless its `Meta.backends` names others.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
        "CACHE": {"TIMEOUT": 60},
    },
}
```

| Key | Required | Meaning |
|---|---|---|
| `BACKEND` | Yes | The dotted path to the backend class. |
| `OPTIONS` | No | Options for the backend. See [Backend options](#backend-options). |
| `CACHE` | No | A result cache for the backend. See [`CACHE`](#cache). |

The backend classes:

| Backend | `BACKEND` |
|---|---|
| PostgreSQL, on a Django database | `django_sift.backends.postgres.PostgresBackend` |
| PostgreSQL, through SQLAlchemy | `python_sift.backends.postgres.PostgresBackend` |
| SQLite, on a Django database | `django_sift.backends.sqlite.SQLiteBackend` |
| SQLite, through SQLAlchemy | `python_sift.backends.sqlite.SQLiteBackend` |
| Elasticsearch | `python_sift.backends.elasticsearch.ElasticsearchBackend` |
| OpenSearch | `python_sift.backends.opensearch.OpenSearchBackend` |
| Meilisearch | `python_sift.backends.meilisearch.MeilisearchBackend` |
| Typesense | `python_sift.backends.typesense.TypesenseBackend` |
| Solr | `python_sift.backends.solr.SolrBackend` |
| Memory | `python_sift.backends.memory.MemoryBackend` |

### `SEARCH_INDEXING`

Default: `{}`, which means `{"mode": "on_commit", "batch_window": 0.5}`.

Controls how changes to models are written to their indexes. See [Keeping indexes in sync](../guides/keeping-in-sync.md).

```python
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}
```

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"on_commit"` | When changes are written. One of `"on_commit"`, `"task"`, `"inline"` or `"off"`. |
| `batch_window` | `0.5` | The number of seconds over which bursts of changes are grouped and written together. `0` writes each change straight away. |
| `task_backend` | Django's default task backend | In task mode, the task backend to enqueue on. |
| `queue_name` | The task backend's default queue | In task mode, the queue to use. |
| `schedule` | Not set | In task mode, the dotted path of a function `fn(using)` called after a commit instead of enqueueing a Django task, such as one that queues a Celery task. `None` leaves pending changes to `sift flush`. See [Background workers](../guides/keeping-in-sync.md#background-workers). |

### `SEARCH_THROTTLE`

Default: `{}`. No requests are throttled.

Rate limits for the search views, counted per client. See [Rate limiting](../guides/security.md#rate-limiting).

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

| Key | Default | Meaning |
|---|---|---|
| `search` | None | A rate such as `"120/min"` for `SearchView` and `SearchJsonView`, and for the beacon sift.js sends when a live search settles. |
| `autocomplete` | None | A rate for the autocomplete views and for facet value search boxes. |
| `click` | None | A rate for click and conversion beacons. |
| `cache` | The coordination cache | The `CACHES` entry that stores the counts. |

DRF's `SearchAPIView` uses DRF's own throttling instead. See [Rate limiting](../guides/security.md#rate-limiting).

### `SEARCH_CLIENT`

Default: not set. A logged-in user is told apart by their user id, and anyone else by `REMOTE_ADDR`. IPv6 addresses count per /64 network.

The dotted path to a function that takes a request and returns a string identifying the client. Rate limits count requests per client, and the analytics app counts different visitors per search. Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address, so set this to read the address your proxy passes on. See [Behind a proxy](../guides/security.md#behind-a-proxy).

### `SEARCH_COORDINATION_CACHE`

Default: `"default"`.

The `CACHES` entry that django-sift's processes share. When an admin changes settings or rules in the search console, the change bumps a version in this cache, and every process reloads within a second. The task mode of indexing uses it to schedule one flush per window, rate limits count requests in it, and the analytics app counts visitors in it.

It must be a cache that every process can reach, such as Redis, Memcached or the database cache. Django's default local-memory cache is separate in each process. With several workers, a change made in the console then only reaches the worker that saved it. A dummy cache keeps nothing, so other processes never reload. `manage.py check` warns about both when `DEBUG` is off.

### `SEARCH_ANALYTICS`

Default: `{}`.

Options of the analytics app, `django_sift.contrib.analytics`. Searches are recorded when the app is in `INSTALLED_APPS`. See [Analytics](../guides/analytics.md#settings).

| Key | Default | Meaning |
|---|---|---|
| `retention_days` | `90` | How many days of counts `prune_search_analytics` keeps. Suggestions look this far back. |
| `suggest_min_visitors` | `10` | How many different visitors must make a search before autocomplete suggests it to others. |
| `attribution_hours` | `24` | How long after a click a conversion still counts for the search that led to it. |
| `remember_clicks` | `True` | Whether clicks are kept in the visitor's session, so conversions can be credited to searches. |

### `SEARCH_TRANSLATIONS`

Default: not set.

The dotted path to a translation source, either a class or an instance. When it is set, it replaces every other source.

When it isn't set, django-sift combines these sources:

- the adapters that installed packages add, such as django-sift-wagtail's adapter for Wagtail;
- an adapter for django-modeltranslation or django-parler, if installed;
- the plain source, which uses `LANGUAGES` and a column per language for fields marked `translate=True`.

See [Languages](../guides/languages.md#where-languages-come-from-translation-sources).

### `SEARCH_QUERYSET_LIMIT`

Default: `10000`.

On search engines, `sift.in_queryset()` sends the queryset's primary keys with every search. A queryset with more objects than this limit raises `django_sift.orm.TooManyObjects`.

The PostgreSQL and SQLite backends run the queryset as a subquery instead, so the limit doesn't apply to them.

## `CACHE`

The `CACHE` key of a `SEARCH_BACKENDS` entry turns on a result cache for that backend. See [Caching](../guides/caching.md).

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The `CACHES` entry to store results in. |
| `TIMEOUT` | `60` | How many seconds a result is kept. |
| `KEY_PREFIX` | `"sift"` | The prefix for cache keys. |
| `MAX_STALENESS` | `0` | When above `0`, invalidations are grouped into windows of this many seconds. |
| `STORE_RAW` | `False` | Whether to also cache the engine's raw response. |

## Backend options

Options go in the `OPTIONS` key of a backend's entry. Every backend accepts `behave_like`, in addition to the options listed below.

### `behave_like`

Default: not set.

Another backend's dotted path, or a dictionary of the form `{"BACKEND": ..., "OPTIONS": {...}}`. The backend then refuses any feature that the other engine doesn't support. sift never connects to the other engine. See [Testing your search](../guides/testing.md#make-the-test-backend-behave-like-production).

### PostgreSQL

See [PostgreSQL](backends/postgres.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | With Django: the `DATABASES` alias. |
| `url`, `engine` | None | Without Django: a SQLAlchemy URL, or an `Engine`. |
| `async_url`, `async_engine` | None | Without Django: an async URL or an `AsyncEngine`, so async searches don't need a worker thread. |
| `table` | `"sift_documents"` | The table that stores every index. |
| `config` | `"english"` | The text search configuration for fields without a `language`. |
| `rank` | `"ts_rank"` | The ranking function: `"ts_rank"` or `"ts_rank_cd"`. |
| `rank_normalization` | `0` | PostgreSQL's rank normalization flags, summed (0 to 63). |
| `fuzzy` | `False` | Enables typo tolerance and "did you mean" through `pg_trgm`. |
| `vectors` | `False` | Enables vector search through `pgvector`. |
| `vector_index` | `{}` | HNSW tuning: `m`, `ef_construction` and `ef_search`. |

### SQLite

See [SQLite](backends/sqlite.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | With Django: the `DATABASES` alias. |
| `url`, `engine` | None | Without Django: a SQLAlchemy URL, or an `Engine`. |
| `table` | `"sift_documents"` | The documents table. |
| `tokenize` | `"unicode61 remove_diacritics 2"` | The FTS5 tokenizer. `"porter unicode61"` adds English stemming. |

### Elasticsearch and OpenSearch

See [Elasticsearch and OpenSearch](backends/elasticsearch.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `hosts` | `["http://localhost:9200"]` | The node URLs. |
| `index_prefix` | `""` | A prefix for index names. |
| `index_settings` | `{}` | Settings for the indexes sift creates, such as shards, replicas, `max_result_window` and `analysis`. |
| `client` | `{}` | Extra arguments for the client, such as `api_key`, `basic_auth` and TLS settings. |
| `model_timeout` | `600` | OpenSearch only: how many seconds to wait for an embedding model to deploy. |

### Meilisearch

See [Meilisearch](backends/meilisearch.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:7700"` | The server URL. |
| `api_key` | None | An API key with rights to manage indexes and documents. |
| `index_prefix` | `""` | A prefix for index names. |
| `max_total_hits` | `1000` | How deep paging by page number can go. |
| `max_values_per_facet` | `100` | The most values returned per facet. |
| `index_settings` | `{}` | Extra index settings, applied after sift's own. |
| `task_timeout` | `30` | How many seconds `WriteResult.wait()` waits for a task. |

### Typesense

See [Typesense](backends/typesense.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `nodes` | `["http://localhost:8108"]` | The node URLs. |
| `api_key` | `""` | An admin API key. |
| `index_prefix` | `""` | A prefix for collection names. |
| `collection_settings` | `{}` | Extra collection options, used when a collection is created. |
| `client` | `{}` | Extra client configuration. |
| `model_timeout` | `600` | How many seconds to wait for an embedding model to download. |

### Solr

See [Solr](backends/solr.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:8983/solr"` | Solr's base URL. |
| `index_prefix` | `""` | A prefix for alias and collection names. |
| `configset` | `"_default"` | The configset that new collections start from. |
| `num_shards` | `1` | The number of shards for new collections. |
| `replication_factor` | `1` | The replication factor for new collections. |
| `commit_within` | `1000` | The number of milliseconds within which writes become searchable. |
| `client` | `{"timeout": 30}` | Extra `httpx.Client` options. |

### Memory

The memory backend has no options of its own.

## Configuring sift without Django

Without Django, configure sift by calling these functions at startup:

| Call | Does |
|---|---|
| `sift.search_backends.configure({...})` | Sets the backends. Takes a dictionary shaped like `SEARCH_BACKENDS`, or a function that returns one. |
| `sift.search_backends.cache_factory = ...` | Sets the function that builds a `ResultCache` from a backend's `CACHE`. See [Caching](../guides/caching.md#caching-without-django). |
| `python_sift.query.cursor.set_secret(key)` | Sets the key that signs cursors. |
| `python_sift.query.synonyms.rules.use(...)` | Sets where synonym rules come from. See [Relevance](../guides/relevance.md). |
| `python_sift.query.stopwords.rules.use(...)` | Sets where stopwords come from. |
| `python_sift.query.curation.rules.use(...)` | Sets where curation rules, such as pinned results, come from. |
| `sift.register_rewriter(fn)` | Adds a query rewriter of your own. |
| `python_sift.configuration.use(provider)` | Sets a provider of field overrides and added fields per index. |
| `python_sift.schema.translations.register(source)` | Registers a translation source. |
| `python_sift.schema.dimensions.register(name, source)` | Registers a dimension source. |

## See also

- [Features per backend](backends/index.md)
- [Management commands](management-commands.md)
