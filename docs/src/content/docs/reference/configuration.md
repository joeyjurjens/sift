---
title: Configuration
description: Configuring backends with search_backends.configure(), the backend classes and their options, behave_like, CACHE, and the other calls made at startup.
---

This page lists how sift is configured in plain Python: the backends, their options, the result cache, and the other functions you call at startup. In Django, the same backend configuration goes in the [`SEARCH_BACKENDS`](django/settings.md#search_backends) setting.

## Configuring backends

`sift.search_backends.configure()` takes a dictionary of backends, keyed by alias:

```python
import python_sift as sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
            "CACHE": {"TIMEOUT": 60},
        },
    }
)
```

An index uses the `"default"` alias unless its `Meta.backends` names others. `configure()` also takes a function that returns the dictionary, which is called when a backend is first used. Calling `configure()` again closes the backends that are open.

| Key | Required | Meaning |
|---|---|---|
| `BACKEND` | Yes | The dotted path to the backend class. |
| `OPTIONS` | No | Options for the backend. See [Backend options](#backend-options). |
| `CACHE` | No | A result cache for the backend. See [`CACHE`](#cache). |

`sift.search_backends` also gives you the backends themselves:

| Call | Does |
|---|---|
| `sift.search_backends["default"]` | The backend of an alias, created on first use. Raises `InvalidBackend` for an alias that isn't configured. |
| `sift.search_backends.close_all()` | Closes every open backend. The next use opens it again. |
| `await sift.search_backends.aclose_all()` | Closes every open backend, including the async clients of the running event loop. Call it when an async application shuts down. |
| `sift.search_backends.supporting(feature)` | The aliases of the backends that support a `sift.Feature`. |

### Backend classes

| Backend | `BACKEND` |
|---|---|
| PostgreSQL | `python_sift.backends.postgres.PostgresBackend` |
| SQLite | `python_sift.backends.sqlite.SQLiteBackend` |
| Elasticsearch | `python_sift.backends.elasticsearch.ElasticsearchBackend` |
| OpenSearch | `python_sift.backends.opensearch.OpenSearchBackend` |
| Meilisearch | `python_sift.backends.meilisearch.MeilisearchBackend` |
| Typesense | `python_sift.backends.typesense.TypesenseBackend` |
| Solr | `python_sift.backends.solr.SolrBackend` |
| Memory | `python_sift.backends.memory.MemoryBackend` |

The PostgreSQL and SQLite backends here connect through SQLAlchemy. django-sift has its own PostgreSQL and SQLite backends, which run on a Django database connection. See [Settings](django/settings.md#search_backends).

## Backend options

Options go in the `OPTIONS` key of a backend's configuration. Every backend accepts `behave_like`, in addition to the options listed below.

### `behave_like`

Default: not set.

Another backend's dotted path, or a dictionary of the form `{"BACKEND": ..., "OPTIONS": {...}}`. The backend then refuses any feature that the other engine doesn't support. sift never connects to the other engine. See [Testing your search](../guides/testing.md#make-the-test-backend-behave-like-production).

### PostgreSQL

See [PostgreSQL](backends/postgres.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | django-sift's backend only: the `DATABASES` alias. |
| `url`, `engine` | None | A SQLAlchemy URL, or an `Engine`. |
| `async_url`, `async_engine` | None | An async URL or an `AsyncEngine`, so async searches don't need a worker thread. |
| `table` | `"sift_documents"` | The table that stores every index. |
| `config` | `"english"` | The text search configuration for fields without a `language`. |
| `rank` | `"ts_rank"` | The ranking function: `"ts_rank"` or `"ts_rank_cd"`. |
| `rank_normalization` | `0` | PostgreSQL's rank normalization flags, summed (0 to 63). |
| `fuzzy` | `False` | Uses `pg_trgm` for typo tolerance and "did you mean" instead of checking the vocabulary in sift. |
| `vectors` | `False` | Uses `pgvector` and HNSW instead of exact vector comparisons in SQL. |
| `vector_index` | `{}` | HNSW tuning: `m`, `ef_construction` and `ef_search`. |

### SQLite

See [SQLite](backends/sqlite.md#options) for details.

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | django-sift's backend only: the `DATABASES` alias. |
| `url`, `engine` | None | A SQLAlchemy URL, or an `Engine`. |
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

## `CACHE`

The `CACHE` key of a backend's configuration turns on a result cache for that backend. Outside Django, set `sift.search_backends.cache_factory` first. See [Caching](../guides/caching.md).

| Key | Default | Meaning |
|---|---|---|
| `TIMEOUT` | `60` | How many seconds a result is kept. |
| `KEY_PREFIX` | `"sift"` | The prefix for cache keys. |
| `MAX_STALENESS` | `0` | When above `0`, invalidations are grouped into windows of this many seconds. |
| `STORE_RAW` | `False` | Whether to also cache the engine's raw response. |
| `ALIAS` | `"default"` | Django only: the `CACHES` entry to store results in. |

## Other calls at startup

| Call | Does |
|---|---|
| `sift.search_backends.configure({...})` | Sets the backends. Takes the dictionary described above, or a function that returns one. |
| `sift.search_backends.cache_factory = ...` | Sets the function that builds a `ResultCache` from a backend's `CACHE`. See [Caching](../guides/caching.md#providing-a-store). |
| `python_sift.query.cursor.set_secret(key)` | Sets the key that signs cursors. |
| `python_sift.query.synonyms.rules.use(...)` | Sets where synonym rules come from. See [Relevance](../guides/relevance.md). |
| `python_sift.query.stopwords.rules.use(...)` | Sets where stopwords come from. |
| `python_sift.query.curation.rules.use(...)` | Sets where curation rules, such as pinned results, come from. |
| `sift.register_rewriter(fn)` | Adds a query rewriter of your own. |
| `python_sift.configuration.use(provider)` | Sets a provider of field overrides and added fields per index. |
| `python_sift.schema.translations.register(source)` | Registers a translation source. |
| `python_sift.schema.dimensions.register(name, source)` | Registers a dimension source. |

## See also

- [Installation](../start/installation.mdx#configure-a-backend)
- [Features per backend](backends/index.md)
- [Django settings](django/settings.md)
