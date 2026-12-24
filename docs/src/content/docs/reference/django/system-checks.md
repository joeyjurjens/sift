---
title: System checks
description: The Django system checks that django-sift and django-sift-modelsearch report, and how to run them.
---

django-sift reports problems it can find before production as Django system checks. This page lists them.

## Running the checks

`python manage.py check` runs them with Django's other checks. django-sift's search checks are tagged `search`, and its cache checks `caches`:

```bash
python manage.py check --tag search
```

`python manage.py sift check` reports the same search checks, except `E000`, and can check every backend as if it were another engine with `--like`. It exits with a non-zero status on errors, or on warnings too with `--strict`. See [Check every search the project runs](../../django/testing.md#check-every-search-the-project-runs).

`python manage.py check --deploy` also asks each engine whether it answers.

## django-sift

| Id | Level | Meaning |
|---|---|---|
| `django_sift.E000` | Error | A `SEARCH_BACKENDS` entry can't be turned into a backend. |
| `django_sift.E100` | Error | An index uses a backend alias that can't be loaded. |
| `django_sift.E101` | Error | The backend would refuse a search that the project runs. |
| `django_sift.E102` | Error | An index has a vector field, but its backend has no vector search. |
| `django_sift.E103` | Error | An index has a filterable geo point field, but its backend can't filter by distance. |
| `django_sift.E104` | Error | Building an index's searches for checking failed. |
| `django_sift.E105` | Error | An index has a `PopularityField` that nothing measures, so its documents can't be indexed. Add `django_sift.contrib.analytics` to `INSTALLED_APPS` after `django_sift` and migrate, give the field a `prepare_<field>()`, or give [`popularity.use()`](../../django/popularity.md#your-own-numbers) a source. |
| `django_sift.E040` | Error | A value in [`SEARCH_ANALYTICS`](settings.md#search_analytics) isn't allowed. The message names the key and says what it has to be. Until it's fixed, the default is used, or for a wrong entry of `popularity_weights`, the entry is ignored. |
| `django_sift.W101` | Warning | A field has an analyzer, but the backend can't apply analyzers per field. |
| `django_sift.W102` | Warning | A field has a `language`, but the backend doesn't stem words in that language. |
| `django_sift.W010` | Warning | With `--deploy` only: an engine doesn't answer. |
| `django_sift.W030` | Warning | When `DEBUG` is off: the [coordination cache](settings.md#search_coordination_cache) isn't shared between processes, so changes made in the search console only reach the worker that saved them. |
| `django_sift.E031` | Error | `SEARCH_THROTTLE` counts requests in a dummy cache, so nothing is throttled. |
| `django_sift.W031` | Warning | `SEARCH_THROTTLE` counts requests in a local-memory cache, so each process counts on its own. |

The search checks, `E101` to `E104`, build the searches the project runs and ask each backend whether it would accept them, without sending anything. They cover each index's text search, search profiles and autocomplete, every search form, the search views in the URLconf and the console's search preview. A backend with `behave_like` is also checked as the engine it imitates. `E105` doesn't build a search. It is reported with the same `search` checks, and without Django as `sift.E105`.

For `W010`, every built-in backend except the memory backend asks its engine. Elasticsearch and OpenSearch ask the cluster for its info, Meilisearch and Typesense ask for their health, Solr asks for its system info, and PostgreSQL and SQLite run `SELECT 1`. Messages leave out user names and passwords, and the SQL backends name their alias rather than their database URL.

## django-sift-modelsearch

| Id | Level | Meaning |
|---|---|---|
| `sift_modelsearch.E001` | Error | A model has several registered sift indexes of the same kind, so it isn't clear which one modelsearch's searches should use. |
| `sift_modelsearch.W001` | Warning | modelsearch's searches of a model use a plain `ModelIndex`, which can't tell subclasses apart. Build the index on `ModelSearchIndex` instead. |
| `sift_modelsearch.W002` | Warning | A model sets `search_auto_update = False`, but sift's change tracking still indexes its changes. |
| `sift_modelsearch.W003` | Warning | A `WAGTAILSEARCH_BACKENDS` or `MODELSEARCH_BACKENDS` entry sets `AUTO_UPDATE: False`, but sift's change tracking still indexes changes. |

See [Taking over indexes](../../wagtail/taking-over.md#taking-over-an-index-in-code) and [Indexing changes](../../wagtail/setup.md#indexing-changes).

## Without Django

The search and field checks come from `python_sift.checks`, which works without Django. `check(indexes, backends)` returns a list of `Issue`s, each with a `level`, an `id` such as `"sift.E101"` and a `message`:

```python
import python_sift as sift
from python_sift import checks

for issue in checks.check(sift.registry, sift.search_backends.__getitem__):
    print(issue.level, issue.id, issue.message)
```

It checks each index's fields and the searches that `checks.index_searches` makes for it: the text search, each search profile and autocomplete. `checks.check_search(search, backend, what="...")` checks one search of your own.

## See also

- [Management commands](management-commands.md)
- [Testing in Django](../../django/testing.md)
- [Exceptions](../exceptions.md)
