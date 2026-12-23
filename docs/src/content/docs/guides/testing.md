---
title: Testing your search
description: Run fast tests on the memory backend, make the test backend refuse what production can't do, and test against your real engine.
---

This page covers testing code that searches. Most tests run on the memory backend, which needs no service. A few tests should run against the engine you use in production. Django's test settings, `TestCase` and `manage.py sift check` are covered in [Testing in Django](../django/testing.md).

## Testing on the memory backend

The memory backend keeps documents in the test process. It supports nearly every feature, and each configured alias has its own documents.

python-sift comes with a pytest plugin, which pytest loads by itself. Its `search_backends` fixture configures a memory backend as `"default"` for one test, and closes it afterwards, so documents don't carry over to the next test. To use it in every test, request it from an autouse fixture:

```python title="conftest.py"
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

## What to assert

For queries with known good answers, [test relevance](testing-relevance.md) against expected and unwanted documents. You can compare two profiles or backends on the same queries before switching.

Assert which documents come back, in what order, and how many. Don't assert scores. Each engine computes relevance in its own way, and the memory backend's score is a simple word count. Tests that check membership, order and counts give the same result on every engine.

## Make the test backend behave like production

The memory and SQLite backends support more than some engines do, such as Meilisearch or Typesense. A search that passes in tests can then fail in production. To catch this, set `behave_like` on the test backend to the backend you use in production:

```python title="conftest.py"
import pytest


@pytest.fixture(autouse=True)
def memory_search(search_backends):
    search_backends["default"] = {
        "BACKEND": "python_sift.backends.memory.MemoryBackend",
        "OPTIONS": {
            "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend"
        },
    }
```

The test backend then only offers features that both backends offer. A feature that either backend emulates counts as emulated. Where both have a limit, such as the largest page size, the stricter one applies.

When a search is refused because of the imitated engine, the error says so:

```text
'text.typo_per_search' is not supported by MeilisearchBackend, which search backend 'default' stands in for (OPTIONS['behave_like']): the backend itself could, but refuses what MeilisearchBackend can't do.
```

The exception's `like` attribute holds the imitated backend's name, here `"MeilisearchBackend"`. sift never connects to that engine. It only reads what the engine supports.

Some options change how an engine handles a feature. For example, PostgreSQL's `fuzzy` option uses trigram similarity for typos. Pass those options as well, in the same shape as a backend's configuration:

```python
"OPTIONS": {
    "behave_like": {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"fuzzy": True},
    }
}
```

## Testing against the real engine

`behave_like` doesn't catch everything. An engine can accept a search and still analyse text or rank results differently from your test backend. Run some tests against the engine you use in production.

With the `testing` extra, `python-sift[testing]`, the plugin also starts engines in containers. Each engine starts once per test run, with Docker or Podman, when a test first asks for it.

The `<engine>_backend` fixtures add a backend for the engine to `search_backends`, set up to work with the container, and return its alias:

```python
from python_sift import indexing

from blog.search import ArticleIndex


def test_finds_articles_on_meilisearch(meilisearch_backend):
    article = {"id": "1", "title": "Climate policy explained"}
    for result in indexing.update(ArticleIndex, [article], using=[meilisearch_backend]):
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

## See also

- [Testing in Django](../django/testing.md)
- [Writing documents](writing-documents.md)
- [Conformance suite](../extending/conformance-suite.md), for testing a backend
