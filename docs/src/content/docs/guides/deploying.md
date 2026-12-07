---
title: Deploying
description: A checklist for running sift in production, in plain Python and in Django.
---

This page is a checklist for taking a project with sift to production. Each item links to the page that covers it. The first part applies to every project. The second part lists what Django projects add.

## Every project

### Check searches against the production engine

Make sure your test backend refuses what production can't do, with [`behave_like`](testing.md#make-the-test-backend-behave-like-production). In CI, run `python_sift.checks.check()` over your indexes with the production configuration. It builds each index's searches and asks the backends whether they would accept them, without sending anything. See [System checks](../reference/django/system-checks.md#without-django).

Run some tests against the real engine as well. See [Testing against the real engine](testing.md#testing-against-the-real-engine).

### Apply index changes on deploy

The first write to an index in a process creates its storage, but doesn't apply later changes. After a deploy that changes an index, run `indexing.setup()` for it. When `setup()` raises `ConfigurationError`, the change can't be made in place, and you need `indexing.rebuild()`. A rebuild swaps the new documents in atomically, so searches keep working while it runs. See [Applying changes to an index](defining-an-index.md#applying-changes-to-an-index) and [Rebuilding an index](writing-documents.md#rebuilding-an-index).

Adding a language, a dimension key or an added field also needs a rebuild.

### Write from a background worker

A write during a request makes the request wait, and an engine outage can fail it. Have a background worker write changes with `indexing.refresh()`. See [Background workers](writing-documents.md#background-workers).

### Sign cursors

If you use cursors, call `python_sift.query.cursor.set_secret(key)` at startup with a secret that is the same in every process. A `Cursor` parameter refuses to work without it. See [Cursors](security.md#cursors).

### Close backends on shutdown

Backends open their connections on first use. In an async application, call `await sift.search_backends.aclose_all()` when it shuts down. See [Search APIs](apis.md).

### Cache results

Repeated searches, such as crawlers going through facet combinations, can be served from a cache. Add `CACHE` to a backend and provide a store that every process shares, such as Redis. See [Caching results](caching.md).

### Limit requests

Search parameters limit query length, selected values and paging depth. They don't limit how often a client searches. Rate-limit search endpoints in your framework or in front of it. See [Security and limits](security.md).

## Django projects

### Run the checks

`python manage.py sift check` builds every search the project runs, including search forms, views and the console's preview, and checks it against the backends. Run it in CI with your production settings, or with `--like` and the production engine's backend. See [Check every search the project runs](../django/testing.md#check-every-search-the-project-runs).

`python manage.py check --deploy` also asks each engine whether it answers, and reports `django_sift.W010` when one doesn't. See [System checks](../reference/django/system-checks.md).

### Set up indexes on deploy

Run these on every deploy, after `migrate`:

```bash
python manage.py sift setup
```

When `setup` says a change needs a rebuild, run `python manage.py sift rebuild`. See [Applying changes to an index](../django/model-indexes.md#applying-changes-to-an-index).

### Share the coordination cache

When an admin changes settings or rules in the search console, every process reloads them through the [coordination cache](../reference/django/settings.md#search_coordination_cache). Task mode and rate limits use it too. With several workers, it must be a cache that every process reaches, such as Redis, Memcached or the database cache. `manage.py check` reports a cache that isn't shared as `django_sift.W030`.

### Choose an indexing mode

The default mode, `on_commit`, writes changes after each commit. A search outage then leaves changes out of the index until the objects are saved again. If every change must reach the index, use task mode with a worker:

- Django's tasks framework, with `SEARCH_INDEXING = {"mode": "task"}` and a task worker running.
- Celery or another queue, with a `schedule` function that calls `flush_outbox()`.
- Cron only, with `"schedule": None` and `python manage.py sift flush` every minute.

In every case, run `sift flush --include-waiting` periodically, so changes whose write failed are retried. See [Task mode](../django/automatic-updates.md#task-mode).

### Cache, throttle and identify clients

- Add `CACHE` to the backends in `SEARCH_BACKENDS` to cache results in Django's cache. See [`CACHE`](../reference/django/settings.md#cache).
- Set `SEARCH_THROTTLE` to rate-limit the search, autocomplete and click endpoints, with counts in a shared cache. See [Rate limiting](../django/security.md#rate-limiting).
- Behind a proxy or load balancer, set `SEARCH_CLIENT` so visitors aren't all counted as the proxy. See [Behind a proxy](../django/security.md#behind-a-proxy).

### Keep `SECRET_KEY` stable

django-sift signs cursors with a key derived from `SECRET_KEY`. Changing it makes outstanding cursors fail with a 404 response.

### Analytics

With the analytics app installed, run `python manage.py prune_search_analytics` daily to remove old days. See [Retention](../django/analytics.md#retention).

## See also

- [Troubleshooting](../troubleshooting.md)
- [Management commands](../reference/django/management-commands.md)
- [Configuration reference](../reference/configuration.md)
