---
title: Testing your search
description: Run fast tests on the memory backend, make the test backend refuse what production can't do, and test against your real engine.
---

This page covers testing code that searches. Most tests run on the memory backend, which needs no service. A few tests should run against the engine you use in production.

## Testing on the memory backend

The memory backend keeps documents in the test process. It supports nearly every feature, and each configured alias has its own documents.

python-sift comes with a pytest plugin, which pytest loads by itself. Its `search_backends` fixture configures a memory backend as `"default"` for one test, and closes it afterwards, so documents don't carry over to the next test. To use it in every test, request it from an autouse fixture:

```python
# conftest.py
import pytest


@pytest.fixture(autouse=True)
def memory_search(search_backends):
    pass
```

```python
from python_sift import indexing

from blog.search import ArticleIndex


def test_finds_articles_by_title():
    indexing.update(
        ArticleIndex,
        [
            {"id": "1", "title": "Climate policy explained"},
            {"id": "2", "title": "Gardening in spring"},
        ],
    )

    results = ArticleIndex.search("climate").execute()

    assert [hit.doc.title for hit in results] == ["Climate policy explained"]
```

The fixture's value is the backends' settings. Add or replace aliases in it within a test:

```python
def test_a_second_backend(search_backends):
    search_backends["archive"] = {
        "BACKEND": "python_sift.backends.memory.MemoryBackend"
    }
```

The fixture also puts back the backends' previous settings and the registered rewriters after the test.

### In a Django project

Set the memory backend in your test settings, and write index changes as part of `save()`:

```python
# settings/test.py
SEARCH_BACKENDS = {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
SEARCH_INDEXING = {"mode": "inline", "batch_window": 0}
```

The default indexing mode, `on_commit`, writes changes when the transaction commits. Django's `TestCase` wraps each test in a transaction that never commits, so those changes would never reach the index. The `inline` mode writes them during `save()` instead.

By default, changes are also grouped and written together over half a second. A `batch_window` of `0` writes each change straight away.

```python
from django.test import TestCase

from blog.models import Article
from blog.sift import ArticleIndex


class ArticleSearchTests(TestCase):
    def test_finds_published_articles_by_title(self):
        Article.objects.create(title="Climate policy explained", status="published")
        Article.objects.create(title="Climate draft", status="draft")

        results = ArticleIndex.search("climate").execute()

        self.assertEqual(
            [hit.doc.title for hit in results], ["Climate policy explained"]
        )
```

sift keeps some state in the process between tests: the backends (the memory backend keeps its documents on the backend), the admin's rules and settings as last loaded, batches of writes waiting for their `batch_window`, and cached results. `django_sift.testing.reset_search()` puts all of it back. Call it around each test with `SearchTestMixin`, put before `TestCase`:

```python
from django.test import TestCase

from django_sift.testing import SearchTestMixin


class ArticleSearchTests(SearchTestMixin, TestCase): ...
```

With pytest, request the `reset_search` fixture. django-sift registers it with pytest, so it needs no `pytest_plugins`:

```python
# conftest.py
import pytest


@pytest.fixture(autouse=True)
def fresh_search(reset_search):
    pass
```

`reset_search()` invalidates the cached results of registered indexes. It doesn't clear sift's throttle counters, which live in Django's cache. Use a local-memory cache in tests and clear it if your tests send many requests to throttled views.

Changing `SEARCH_BACKENDS` with `override_settings`, or pytest-django's `settings` fixture, closes the backends, so the next search uses the new settings.

Search rules and field settings saved in the admin, or through their models, apply at once in the test that saved them, also inside `TestCase`'s transaction.

## What to assert

Assert which documents come back, in what order, and how many. Don't assert scores. Each engine computes relevance in its own way, and the memory backend's score is a simple word count. Tests that check membership, order and counts give the same result on every engine.

## Make the test backend behave like production

The memory and SQLite backends support more than some engines do, such as Meilisearch or Typesense. A search that passes in tests can then fail in production. To catch this, set `behave_like` on the test backend to the backend you use in production:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.memory.MemoryBackend",
        "OPTIONS": {
            "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend"
        },
    },
}
```

The test backend then only offers features that both backends offer. A feature that either backend emulates counts as emulated. Where both have a limit, such as the largest page size, the stricter one applies.

When a search is refused because of the imitated engine, the error says so:

```text
'ranking.boost' is not supported by MeilisearchBackend, which search backend 'default' stands in for (OPTIONS['behave_like']): the backend itself could, but refuses what MeilisearchBackend can't do.
```

The exception's `like` attribute holds the imitated backend's name, here `"MeilisearchBackend"`. sift never connects to that engine. It only reads what the engine supports.

Some options change what an engine can do. PostgreSQL's `fuzzy` option is an example. Pass those options as well, in the same shape as a `SEARCH_BACKENDS` entry:

```python
"OPTIONS": {
    "behave_like": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"fuzzy": True},
    }
}
```

## Check every search the project runs

In a Django project, `python manage.py sift check` builds the searches your project runs and asks each backend whether it would accept them. It doesn't send anything to the engines. It checks:

- the text search, search profiles and autocomplete of each index;
- every search form, empty and with text, including adjustments made in the admin;
- every search view in your URLconf, built as it would be for an anonymous visitor, with its form, filterset and `get_base_search()`;
- the search preview in the search console.

Run it in CI with your production settings, so that each index is checked against the engines it uses:

```bash
DJANGO_SETTINGS_MODULE=project.settings.production python manage.py sift check
```

If you can't load the production settings in CI, use `--like`. Every backend is then checked as if it were that engine:

```bash
python manage.py sift check --like python_sift.backends.elasticsearch.ElasticsearchBackend
```

The command exits with a non-zero status when it finds errors. Error `django_sift.E101` means a backend would refuse a search. Warnings, such as `W101` and `W102`, point at field settings the engine ignores. Pass `--strict` to fail on warnings too. See [Exceptions](../reference/exceptions.md#django-checks) for every check.

`python manage.py check` runs the same checks as Django system checks, tagged `search`.

## Testing against the real engine

Neither `behave_like` nor `sift check` catches everything. An engine can accept a search and still analyse text or rank results differently from your test backend. Run some tests against the engine you use in production.

With the `testing` extra, `python-sift[testing]`, the plugin also starts engines in containers. Each engine starts once per test run, with Docker or Podman, when a test first asks for it.

The `<engine>_backend` fixtures add a backend for the engine to `search_backends`, set up to work with the container, and return its alias:

```python
from python_sift import indexing

from blog.search import ArticleIndex


def test_finds_articles_on_meilisearch(meilisearch_backend):
    article = {"id": "1", "title": "Climate policy explained"}
    for result in indexing.update(
        ArticleIndex, [article], using=[meilisearch_backend]
    ):
        result.wait()

    search = ArticleIndex.search("climate").using(meilisearch_backend)

    assert search.execute().total == 1
```

The `<engine>_url` fixtures return the running engine's URL, to configure a backend yourself.

| Backend fixture | URL fixture | Engine |
|---|---|---|
| `postgres_backend` | `postgres_url` | PostgreSQL |
| `elasticsearch_backend` | `elasticsearch_url` | Elasticsearch |
| `opensearch_backend` | `opensearch_url` | OpenSearch |
| `meilisearch_backend` | `meilisearch_url` | Meilisearch |
| `typesense_backend` | `typesense_url` | Typesense |
| `solr_backend` | `solr_url` | Solr |

The backend fixtures put `sift_test_` before index names. The Typesense container is started with the API key `sift-test`, and the PostgreSQL backend connects with psycopg.

To use a service that is already running instead of a container, set `SIFT_TEST_<SERVICE>_URL`, for example `SIFT_TEST_MEILISEARCH_URL=http://localhost:7700`. To run another version of an engine, set `SIFT_TEST_<SERVICE>_IMAGE`, for example `SIFT_TEST_SOLR_IMAGE=solr:9.9`. To choose the container runtime, set `SIFT_CONTAINER_RUNTIME` to `docker` or `podman`.

When no container runtime is found, or an engine doesn't start, the tests that need it are skipped. When the `CI` environment variable is set, they fail instead, so they can't silently stop running in CI.

### Waiting for writes

On Elasticsearch, OpenSearch, Solr and Meilisearch, a write becomes searchable some time after the request returns. Wait for the writes before you search:

```python
from python_sift import indexing

for result in indexing.update(ArticleIndex, [article]):
    result.wait()
```

### PostgreSQL and SQLite in Django

Django's PostgreSQL and SQLite backends write to the search table on Django's own database connection. The transaction that `TestCase` rolls back after each test therefore undoes the search writes too.

## See also

- [Keeping indexes in sync](keeping-in-sync.md)
- [Conformance suite](../reference/conformance-suite.md), for testing a backend
- [Management commands](../reference/management-commands.md)
