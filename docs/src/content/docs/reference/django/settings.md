---
title: Settings
description: The Django settings that django-sift reads, with their defaults.
---

This page lists the Django settings that django-sift reads. The options of each backend, and configuring sift without Django, are in the [configuration reference](../configuration.md).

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
| `OPTIONS` | No | Options for the backend. See [Backend options](../configuration.md#backend-options). |
| `CACHE` | No | A result cache for the backend. See [`CACHE`](#cache). |

The backend classes are listed in the [configuration reference](../configuration.md#backend-classes). In Django, use django-sift's PostgreSQL and SQLite backends, which run on a Django database connection:

| Backend | `BACKEND` |
|---|---|
| PostgreSQL, on a Django database | `django_sift.backends.postgres.PostgresBackend` |
| SQLite, on a Django database | `django_sift.backends.sqlite.SQLiteBackend` |

Their `database` option names one of your `DATABASES`, `"default"` by default. The search engines use the backends from `python_sift.backends`:

| Backend | `BACKEND` |
|---|---|
| Elasticsearch | `python_sift.backends.elasticsearch.ElasticsearchBackend` |
| OpenSearch | `python_sift.backends.opensearch.OpenSearchBackend` |
| Meilisearch | `python_sift.backends.meilisearch.MeilisearchBackend` |
| Typesense | `python_sift.backends.typesense.TypesenseBackend` |
| Solr | `python_sift.backends.solr.SolrBackend` |
| Memory | `python_sift.backends.memory.MemoryBackend` |

### `SEARCH_INDEXING`

Default: `{}`, which means `{"mode": "on_commit", "batch_window": 0.5}`.

Controls how changes to models are written to their indexes. See [Automatic updates](../../django/automatic-updates.md).

```python
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}
```

| Key | Default | Meaning |
|---|---|---|
| `mode` | `"on_commit"` | When changes are written. One of `"on_commit"`, `"task"`, `"inline"` or `"off"`. |
| `batch_window` | `0.5` | The number of seconds over which bursts of changes are grouped and written together. `0` writes each change straight away. |
| `task_backend` | Django's default task backend | In task mode, the task backend to enqueue on. |
| `queue_name` | The task backend's default queue | In task mode, the queue to use. |
| `schedule` | Not set | In task mode, the dotted path of a function `fn(using)` called after a commit instead of enqueueing a Django task, such as one that queues a Celery task. `None` leaves pending changes to `sift flush`. See [Task mode with Celery](../../django/automatic-updates.md#task-mode-with-celery). |

### `SEARCH_THROTTLE`

Default: `{}`. No requests are throttled.

Rate limits for the search views, counted per client. See [Rate limiting](../../django/security.md#rate-limiting).

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

| Key | Default | Meaning |
|---|---|---|
| `search` | None | A rate such as `"120/min"` for `SearchView` and `SearchJsonView`, and for the beacon sift.js sends when a live search settles. |
| `autocomplete` | None | A rate for the autocomplete views and for facet value search boxes. |
| `click` | None | A rate for click and conversion beacons. |
| `cache` | The coordination cache | The `CACHES` entry that stores the counts. |

DRF's `SearchAPIView` uses DRF's own throttling instead. See [Rate limiting](../../django/security.md#rate-limiting).

### `SEARCH_CLIENT`

Default: not set. A logged-in user is told apart by their user id, and anyone else by `REMOTE_ADDR`. IPv6 addresses count per /64 network.

The dotted path to a function that takes a request and returns a string identifying the client. Rate limits count requests per client, and the analytics app counts different visitors per search. Behind a proxy or load balancer, `REMOTE_ADDR` is the proxy's address, so set this to read the address your proxy passes on. See [Behind a proxy](../../django/security.md#behind-a-proxy).

### `SEARCH_COORDINATION_CACHE`

Default: `"default"`.

The `CACHES` entry that django-sift's processes share. When an admin changes settings or rules in the search console, the change bumps a version in this cache, and every process reloads within a second. The task mode of indexing uses it to schedule one flush per window, rate limits count requests in it, and the analytics app counts visitors in it.

It must be a cache that every process can reach, such as Redis, Memcached or the database cache. Django's default local-memory cache is separate in each process. With several workers, a change made in the console then only reaches the worker that saved it. A dummy cache keeps nothing, so other processes never reload. `manage.py check` warns about both when `DEBUG` is off.

### `SEARCH_ANALYTICS`

Default: `{}`.

Options of the analytics app, `django_sift.contrib.analytics`. Searches are recorded when the app is in `INSTALLED_APPS`. See [Analytics](../../django/analytics.md#settings).

| Key | Default | Allowed | Meaning |
|---|---|---|---|
| `retention_days` | `90` | A whole number from 1 to 36,500 | How many days of counts `prune_search_analytics` keeps. Suggestions look this far back. |
| `suggest_min_visitors` | `10` | A whole number from 0 to 1,000,000,000 | How many different visitors must make a search before autocomplete suggests it to others. |
| `attribution_hours` | `24` | A number above 0, up to 876,000 | How long after a click a conversion still counts for the search that led to it. |
| `remember_clicks` | `True` | `True` or `False` | Whether clicks are kept in the visitor's session, so conversions can be credited to searches. |
| `popularity_half_life` | `30` | A number of days above 0, up to 36,500 | Days until a click or conversion counts for half in [popularity](../../django/popularity.md). |
| `popularity_weights` | `{}` | A dictionary of kinds and numbers from 0 to 1,000,000 | How many clicks a conversion of each kind is worth in popularity, such as `{"purchase": 20}`. A kind is lowercase letters, digits, `_` and `-`, up to 40 characters. A kind that isn't listed is worth 10. |

`SEARCH_ANALYTICS` itself must be a dictionary. A value that isn't allowed counts as its default, so a typo never breaks a page. In `popularity_weights`, an entry that isn't allowed is left out. `manage.py check` reports each one as [`django_sift.E040`](system-checks.md).

### `SEARCH_TRANSLATIONS`

Default: not set.

The dotted path to a translation source, either a class or an instance. When it is set, it replaces every other source.

When it isn't set, django-sift combines these sources:

- the adapters that installed packages add, such as django-sift-wagtail's adapter for Wagtail;
- an adapter for django-modeltranslation or django-parler, if installed;
- the plain source, which uses `LANGUAGES` and a column per language for fields marked `translate=True`.

See [Languages](../../guides/languages.md#where-languages-come-from-translation-sources).

### `SEARCH_QUERYSET_LIMIT`

Default: `10000`.

On search engines, `sift.in_queryset()` sends the queryset's primary keys with every search. A queryset with more objects than this limit raises `django_sift.orm.TooManyObjects`.

The PostgreSQL and SQLite backends run the queryset as a subquery instead, so the limit doesn't apply to them.

## `CACHE`

The `CACHE` key of a `SEARCH_BACKENDS` entry turns on a result cache for that backend. In Django, results are stored in one of the caches from Django's `CACHES` setting. See [Caching](../../guides/caching.md).

| Key | Default | Meaning |
|---|---|---|
| `ALIAS` | `"default"` | The `CACHES` entry to store results in. |
| `TIMEOUT` | `60` | How many seconds a result is kept. |
| `KEY_PREFIX` | `"sift"` | The prefix for cache keys. |
| `MAX_STALENESS` | `0` | When above `0`, invalidations are grouped into windows of this many seconds. |
| `STORE_RAW` | `False` | Whether to also cache the engine's raw response. |

## See also

- [Configuration reference](../configuration.md)
- [Management commands](management-commands.md)
- [System checks](system-checks.md)
