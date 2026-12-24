---
title: Troubleshooting
description: Common problems with sift and django-sift, what causes them, and how to fix them.
---

This page lists problems people run into, with their cause and the fix. Each entry links to the page that covers the topic.

## A document I just wrote isn't found

On Elasticsearch, OpenSearch, Solr and Meilisearch, a write becomes searchable some time after the request returns. Call `.wait()` on the results of the write, or `await` them in async code:

```python
from python_sift import indexing

for result in indexing.update(ArticleIndex, [article]):
    result.wait()
```

See [When writes become visible](guides/writing-documents.md#when-writes-become-visible).

## Saved objects don't show up in Django tests

The default indexing mode, `on_commit`, writes changes when the transaction commits. Django's `TestCase` wraps each test in a transaction that never commits, so the changes never reach the index. Use `inline` mode without batching in your test settings:

```python title="settings/test.py"
SEARCH_INDEXING = {"mode": "inline", "batch_window": 0}
```

See [Testing in Django](django/testing.md#test-settings).

## Results or rules leak from one test into the next

sift keeps backends, the admin's rules as last loaded, batches of writes and cached results in the process. With pytest, use the `search_backends` fixture, which gives each test a fresh memory backend. In Django, also use `SearchTestMixin` or the `reset_search` fixture. See [Testing on the memory backend](guides/testing.md#testing-on-the-memory-backend) and [Resetting state between tests](django/testing.md#resetting-state-between-tests).

## Rules saved in a test don't apply, or apply too long

Search rules and field settings saved in the admin, or through their models, apply at once in the test that saved them, also inside `TestCase`'s transaction. A rolled-back change isn't kept loaded. If a later test still sees rules, reset sift's state between tests as described above.

## Changing `SEARCH_BACKENDS` in a test has no effect

`override_settings` and pytest-django's `settings` fixture close the backends when `SEARCH_BACKENDS` changes, so the next search uses the new settings. If you change the setting another way, call `sift.search_backends.close_all()`. Outside Django, call `sift.search_backends.configure()` again, which closes the open backends.

## `UnsupportedFeature` in tests, but the backend could do it

The backend has `behave_like` set and stands in for an engine that can't do it. The error message names that engine, and the exception's `like` attribute holds its class name. The search would fail in production, so change the search or pick the feature per backend. See [Make the test backend behave like production](guides/testing.md#make-the-test-backend-behave-like-production).

## `UnsupportedFeature` in production

The backend doesn't support a feature the search uses. For example, Meilisearch can't apply `boost()`, and Meilisearch and Typesense take at most 5 different conditions in `boost_if()`. This never depends on how many documents match: a feature that works in development works in production. The exception is a page beyond the engine's paging limit, such as `max_total_hits` on Meilisearch. [Features per backend](reference/backends/index.md) lists what each backend supports. To catch unsupported features before production, set `behave_like` on your test backend and run the [checks](reference/django/system-checks.md).

## Long or unusual document ids on Meilisearch

Meilisearch only accepts keys made of a few characters. sift spells every id out in `a-z`, `0-9`, `-` and `_`, so any id works, but an id can be at most 468 characters once spelled out. A longer id raises `DocumentError` when it's written. See [Meilisearch document ids](reference/backends/meilisearch.md#document-ids).

## Console changes only reach some workers

When an admin changes settings or rules in the search console, the other processes reload them through the coordination cache. Django's default local-memory cache is separate in each process, so with several workers the change only reaches the worker that saved it. Point [`SEARCH_COORDINATION_CACHE`](reference/django/settings.md#search_coordination_cache) at a cache every process shares, such as Redis, Memcached or the database cache. `manage.py check` reports this as `django_sift.W030`.

## Rate limits don't work, or are too loose

Throttle counts must be kept in a cache every process shares. A dummy cache counts nothing (`django_sift.E031`), and a local-memory cache counts per process (`django_sift.W031`). Behind a proxy, every visitor has the proxy's address unless you set `SEARCH_CLIENT`. See [Rate limiting](django/security.md#rate-limiting).

## `RebuildRunning`

Only one rebuild of an index can run at a time. A rebuild that was killed leaves its marker behind. If no rebuild is running, discard the marker with `indexing.rebuild(..., force=True)` or `manage.py sift rebuild --force`. See [Rebuilding an index](guides/writing-documents.md#rebuilding-an-index).

## `ConfigurationError` from `setup`

The index changed in a way the engine can't apply in place, such as a new field type or language. Rebuild the index. See [Applying changes to an index](guides/defining-an-index.md#applying-changes-to-an-index).

## `ConfigurationError` from a `Cursor` parameter

Cursors must be signed. Outside Django, call `python_sift.query.cursor.set_secret(key)` at startup. django-sift sets the secret from `SECRET_KEY`. See [Cursors](guides/security.md#cursors).

## `InvalidBackend` for a backend with `CACHE`

Outside Django, a backend with a `CACHE` setting needs `sift.search_backends.cache_factory`, set before the backends are configured. See [Providing a store](guides/caching.md#providing-a-store).

## Changes made with `QuerySet.update()` aren't indexed

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL don't send signals, so django-sift doesn't see them. Re-index the objects with `indexing.refresh()`. See [Changes Django doesn't signal](django/automatic-updates.md#changes-django-doesnt-signal).

## See also

- [Exceptions](reference/exceptions.md)
- [System checks](reference/django/system-checks.md)
- [Deploying](guides/deploying.md)
