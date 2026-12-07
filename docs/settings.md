# Settings

Every setting in one place. Defaults are what you get when a key is left out.

## Django settings

### `SEARCH_BACKENDS`

```python
SEARCH_BACKENDS = {
    "<alias>": {
        "BACKEND": "dotted.path.to.Backend",
        "OPTIONS": {...},  # per backend, see below
        "CACHE": {...},  # optional result cache
    },
}
```

`OPTIONS` per backend; the backend pages explain each option:

| Backend | Options (default) |
|---|---|
| [PostgreSQL](backends/postgres.md) | `database` (`"default"`, Django) or `url`/`engine` and `async_url`/`async_engine` (without Django), `table` (`"sift_documents"`), `config` (`"english"`), `rank` (`"ts_rank"`), `rank_normalization` (`0`), `fuzzy` (`False`), `vectors` (`False`), `vector_index` (`{}`) |
| [SQLite](backends/sqlite.md) | `database` (`"default"`), `table` (`"sift_documents"`), `tokenize` (`"unicode61 remove_diacritics 2"`) |
| [Elasticsearch / OpenSearch](backends/elasticsearch.md) | `hosts` (`["http://localhost:9200"]`), `index_prefix` (`""`), `index_settings` (`{}`), `client` (`{}`); OpenSearch also `model_timeout` (`600`) |
| [Meilisearch](backends/meilisearch.md) | `url` (`"http://localhost:7700"`), `api_key`, `index_prefix`, `max_total_hits` (`1000`), `max_values_per_facet` (`100`), `index_settings` (`{}`), `task_timeout` (`30`) |
| [Typesense](backends/typesense.md) | `nodes` (`["http://localhost:8108"]`), `api_key`, `index_prefix`, `collection_settings` (`{}`), `client` (`{}`), `model_timeout` (`600`, seconds to wait for [engine embedding](vectors.md#embedding-in-the-engine) models) |
| [Solr](backends/solr.md) | `url` (`"http://localhost:8983/solr"`), `index_prefix`, `configset` (`"_default"`), `num_shards` (`1`), `replication_factor` (`1`), `commit_within` (`1000` ms), `client` (`{"timeout": 30}`) |
| [Memory](backends/memory.md) | none |

Every backend also takes `behave_like`: another backend's dotted path (or `{"BACKEND": ..., "OPTIONS": {...}}`), so it refuses what that engine can't do; see [catching unsupported features](backends/README.md#catching-unsupported-features-before-production).

`CACHE` (see [Caching](caching.md)):

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The `CACHES` entry to use |
| `TIMEOUT` | `60` | Seconds a result is kept |
| `KEY_PREFIX` | `"sift"` | Prefix for cache keys |
| `MAX_STALENESS` | `0` | Above 0: coalesce invalidations into windows of this many seconds |
| `STORE_RAW` | `False` | Also cache the engine's raw response (`results.raw`) |

### `SEARCH_INDEXING`

See [Keeping model indexes in sync](django/syncing.md).

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"on_commit"` | `"on_commit"`, `"task"`, `"inline"` or `"off"` |
| `batch_window` | `0.5` | Seconds over which bursts of changes are written together; `0` writes each change at once |
| `task_backend` | Django's default | Task mode: the Django task backend to enqueue on |
| `queue_name` | the backend's default | Task mode: the queue |

### `SEARCH_QUERYSET_LIMIT`

How many objects `sift.in_queryset()` may hold on a search engine, which gets them as document ids with every search (the database backends run the queryset as a subquery, without a limit). Default `10000`; a larger queryset raises `django_sift.orm.TooManyObjects`. See [querysets in a search](django/database-backends.md#using-querysets-in-a-search).

### `SEARCH_THROTTLE`

Rate limits for the search views. Off until set; see [Security in Django](django/security.md).

| Key | Default | Meaning |
|---|---|---|
| `search` | none | e.g. `"120/min"`, for `SearchView`, `SearchJsonView`, `SearchAPIView` |
| `autocomplete` | none | e.g. `"600/min"`, for the autocomplete views |
| `click` | none | e.g. `"60/min"`, for click beacons sent to the search views (Insights' click-through) |
| `cache` | `"default"` | The `CACHES` entry that keeps the counts; shared across processes |
| `client` | user id, or `REMOTE_ADDR` | Dotted path to `function(request) -> str`, e.g. to read the client address your proxy sets |

Views can use another rate key with `search_throttle_scope = "..."`, or opt out with `None`.

### `SEARCH_TRANSLATIONS`

The project's translation source ([languages](languages.md#where-languages-come-from-translation-sources)): a dotted path to a class or instance. Unset: adapters for django-modeltranslation and django-parler when installed, and those packages add (django-sift-wagtail: Wagtail's locales), else the site's `LANGUAGES` with a column per language.

### `SEARCH_ANALYTICS`

Recording what visitors search for; see [Admin](django/admin.md#search-analytics).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `False` | Record searches |
| `retention_days` | `90` | `sift prune` removes queries not searched this long |
| `suggest_min_searches` | `5` | How often a search must be made before the autocomplete suggests it to others |
| `attribution_hours` | `24` | How long after a click on a result a conversion still counts for the search ([conversions](django/admin.md#search-analytics)) |
| `beacon_kinds` | `["add_to_cart"]` | The conversion kinds a button on a result (`data-sift-convert`) may report; others only through `conversions.record()` |

### Other Django settings sift reads

- **`SECRET_KEY`** signs cursors, so forged ones are refused.

## Without Django

| Call | Does |
|---|---|
| `sift.search_backends.configure({...})` | the backends, shaped like `SEARCH_BACKENDS` (also takes a callable that returns them) |
| `sift.search_backends.cache_factory = ...` | how a backend's `CACHE` setting becomes a `ResultCache`; see [Caching](caching.md#without-django) |
| `sift.query.cursor.set_secret(key)` | sign cursors |
| `sift.query.synonyms.rules.use(...)`, `sift.query.stopwords.rules.use(...)`, `sift.query.curation.rules.use(...)` | relevance rules; see [Relevance tuning](relevance.md) |
| `sift.register_rewriter(fn)` | your own query rewriter |
| `sift.configuration.use(provider)` | [index configuration](indexes.md#attributes-fields-added-without-code): field overrides and added fields, per index |

## Per index and per field

- [Meta options](indexes.md#meta-options): `name`, `model`, `description`, `backends`, `related`, `abstract`.
- [Field flags and options](indexes.md#what-a-field-is-used-for-flags): `searchable`, `filterable`, `facetable`, `sortable`, `null`, `source`, `boost`, `autocomplete`, `label`, `language`, `options` (per engine).
- [Attribute sources](indexes.md#attributes-fields-added-without-code): `sift.Attributes(source)`.
