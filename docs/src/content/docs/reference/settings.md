---
title: Settings
description: Every Django setting and backend option sift reads, with defaults.
---

## Django settings

| Setting | Purpose |
|---|---|
| [`SEARCH_BACKENDS`](#search_backends) | The backends, by alias. Required. |
| [`SEARCH_INDEXING`](#search_indexing) | How model changes are written to indexes |
| [`SEARCH_THROTTLE`](#search_throttle) | Rate limits for search views |
| [`SEARCH_ANALYTICS`](#search_analytics) | Recording what visitors search for |
| [`SEARCH_TRANSLATIONS`](#search_translations) | The translation source |
| [`SEARCH_QUERYSET_LIMIT`](#search_queryset_limit) | The most objects `sift.in_queryset()` may send to a search engine |
| `SECRET_KEY` | Signs pagination cursors |

### `SEARCH_BACKENDS`

Shaped like `DATABASES`:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
        "CACHE": {"TIMEOUT": 60},  # optional
    },
}
```

| Key | Meaning |
|---|---|
| `BACKEND` | Dotted path to the backend class |
| `OPTIONS` | Per backend; see [Backend options](#backend-options) |
| `CACHE` | Optional result cache; see [`CACHE`](#cache) |

Backend classes:

| Backend | `BACKEND` |
|---|---|
| PostgreSQL | `django_sift.backends.postgres.PostgresBackend` (on a Django database), `python_sift.backends.postgres.PostgresBackend` (SQLAlchemy) |
| SQLite | `django_sift.backends.sqlite.SQLiteBackend`, `python_sift.backends.sqlite.SQLiteBackend` |
| Elasticsearch | `python_sift.backends.elasticsearch.ElasticsearchBackend` |
| OpenSearch | `python_sift.backends.opensearch.OpenSearchBackend` |
| Meilisearch | `python_sift.backends.meilisearch.MeilisearchBackend` |
| Typesense | `python_sift.backends.typesense.TypesenseBackend` |
| Solr | `python_sift.backends.solr.SolrBackend` |
| Memory | `python_sift.backends.memory.MemoryBackend` |

### `SEARCH_INDEXING`

```python
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}
```

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"on_commit"` | `"on_commit"`, `"task"`, `"inline"` or `"off"`. See [Keeping indexes in sync](../guides/keeping-in-sync.md). |
| `batch_window` | `0.5` | Seconds over which bursts of changes are written together. `0` writes each change at once. |
| `task_backend` | Django's default | Task mode: the task backend to enqueue on |
| `queue_name` | the backend's default | Task mode: the queue |

### `SEARCH_THROTTLE`

Off until set. See [Rate limiting](../guides/security.md#rate-limiting).

| Key | Default | Meaning |
|---|---|---|
| `search` | none | A rate such as `"120/min"`, for `SearchView`, `SearchJsonView` and `SearchAPIView` |
| `autocomplete` | none | For the autocomplete views and facet search boxes |
| `click` | none | For click beacons |
| `cache` | `"default"` | The `CACHES` entry that keeps the counts |
| `client` | user id, or `REMOTE_ADDR` | Dotted path to `function(request) -> str` |

### `SEARCH_ANALYTICS`

See [Analytics](../guides/analytics.md).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `False` | Record searches |
| `retention_days` | `90` | `sift prune` removes queries not searched this long |
| `suggest_min_searches` | `5` | Searches needed before autocomplete suggests a query to others |
| `attribution_hours` | `24` | How long after a click a conversion counts for its search |
| `beacon_kinds` | `["add_to_cart"]` | Conversion kinds a `data-sift-convert` button may report |

### `SEARCH_TRANSLATIONS`

A dotted path to a translation source class or instance. Unset: sources registered by installed packages, then adapters for django-modeltranslation, django-parler and Wagtail, then `LANGUAGES` with a column per language. See [Languages](../guides/languages.md#where-languages-come-from-translation-sources).

### `SEARCH_QUERYSET_LIMIT`

Default `10000`. On search engines, `sift.in_queryset()` sends the queryset's primary keys with every search; a larger queryset raises `django_sift.orm.TooManyObjects`. The database backends run the queryset as a subquery, without a limit.

## `CACHE`

A backend's optional result cache. See [Caching](../guides/caching.md).

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The `CACHES` entry |
| `TIMEOUT` | `60` | Seconds a result is kept |
| `KEY_PREFIX` | `"sift"` | Prefix for cache keys |
| `MAX_STALENESS` | `0` | Above 0: group invalidations into windows of this many seconds |
| `STORE_RAW` | `False` | Also cache the engine's raw response |

## Backend options

Every backend also takes `behave_like`: another backend's dotted path, or `{"BACKEND": ..., "OPTIONS": {...}}`. The backend then refuses what that engine can't do. See [Testing](../guides/testing.md#make-the-test-backend-behave-like-production).

### PostgreSQL

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django: the `DATABASES` alias |
| `url`, `engine` | | Without Django: a SQLAlchemy URL, or an `Engine` |
| `async_url`, `async_engine` | | Without Django: an async URL or `AsyncEngine`, so async searches don't use a thread |
| `table` | `"sift_documents"` | The table every index is stored in |
| `config` | `"english"` | Text search configuration for fields without a `language` |
| `rank` | `"ts_rank"` | `"ts_rank"` or `"ts_rank_cd"` |
| `rank_normalization` | `0` | PostgreSQL's rank normalization flags |
| `fuzzy` | `False` | Typo tolerance and "did you mean", through `pg_trgm` |
| `vectors` | `False` | Vector search, through `pgvector` |
| `vector_index` | `{}` | HNSW tuning: `m`, `ef_construction`, `ef_search` |

### SQLite

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django: the `DATABASES` alias |
| `url`, `engine` | | Without Django: a SQLAlchemy URL or `Engine` |
| `table` | `"sift_documents"` | The documents table |
| `tokenize` | `"unicode61 remove_diacritics 2"` | The FTS5 tokenizer. `"porter unicode61"` adds English stemming. |

### Elasticsearch and OpenSearch

| Option | Default | Meaning |
|---|---|---|
| `hosts` | `["http://localhost:9200"]` | Node URLs |
| `index_prefix` | `""` | Prefix for index names |
| `index_settings` | `{}` | Settings for created indexes: shards, replicas, `max_result_window`, `analysis` |
| `client` | `{}` | Extra client arguments: `api_key`, `basic_auth`, TLS |
| `model_timeout` | `600` | OpenSearch: seconds to wait for an embedding model to deploy |

### Meilisearch

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:7700"` | Server URL |
| `api_key` | | An API key with index and document rights |
| `index_prefix` | `""` | Prefix for index names |
| `max_total_hits` | `1000` | How deep paging can go |
| `max_values_per_facet` | `100` | Values per facet |
| `index_settings` | `{}` | Extra index settings, applied last |
| `task_timeout` | `30` | Seconds `WriteResult.wait()` waits for a task |

### Typesense

| Option | Default | Meaning |
|---|---|---|
| `nodes` | `["http://localhost:8108"]` | Node URLs |
| `api_key` | | An admin API key |
| `index_prefix` | `""` | Prefix for collection names |
| `collection_settings` | `{}` | Extra collection options, used when a collection is created |
| `client` | `{}` | Extra client configuration |
| `model_timeout` | `600` | Seconds to wait for an embedding model to download |

### Solr

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:8983/solr"` | Solr's base URL |
| `index_prefix` | `""` | Prefix for alias and collection names |
| `configset` | `"_default"` | The configset new collections start from |
| `num_shards`, `replication_factor` | `1`, `1` | For new collections |
| `commit_within` | `1000` | Milliseconds within which writes become searchable |
| `client` | `{"timeout": 30}` | Extra `httpx.Client` options |

### Memory

No options.

## Without Django

| Call | Does |
|---|---|
| `sift.search_backends.configure({...})` | The backends, shaped like `SEARCH_BACKENDS`, or a function returning them |
| `sift.search_backends.cache_factory = ...` | Builds a `ResultCache` from a backend's `CACHE`; see [Caching](../guides/caching.md#without-django) |
| `python_sift.query.cursor.set_secret(key)` | Sign cursors |
| `python_sift.query.synonyms.rules.use(...)`, `python_sift.query.stopwords.rules.use(...)`, `python_sift.query.curation.rules.use(...)` | Relevance rules; see [Relevance](../guides/relevance.md) |
| `sift.register_rewriter(fn)` | A query rewriter of your own |
| `python_sift.configuration.use(provider)` | Field overrides and added fields per index |
| `python_sift.schema.translations.register(source)` | A translation source |
| `python_sift.schema.dimensions.register(name, source)` | A dimension source |

## Next

- [Backends reference](backends/index.md)
- [Management commands](management-commands.md)
