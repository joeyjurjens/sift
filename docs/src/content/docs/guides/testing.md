---
title: Testing your search
description: Fast tests on the memory backend, tests against your real engine, and checks that catch unsupported searches before production.
---

For most tests, use the memory backend and write changes inline:

```python
# settings/test.py
SEARCH_BACKENDS = {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
SEARCH_INDEXING = {"mode": "inline", "batch_window": 0}
```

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

- **`inline`** writes during `save()`. The default `on_commit` mode waits for a commit, which Django's `TestCase` never does.
- **`batch_window: 0`** writes each change at once, instead of grouping changes over half a second.
- **The memory backend** supports nearly everything, with no service to run. Each alias has its own documents.

Clear the memory backend between tests so documents don't leak from one test to the next:

```python
import pytest
import python_sift as sift


@pytest.fixture(autouse=True)
def fresh_search():
    sift.search_backends.close_all()
    yield
    sift.search_backends.close_all()
```

## What to assert

Assert membership, order and counts, not scores. Each engine computes relevance its own way, and the memory backend's score is a simple word count. Tests that check which documents come back, and in what order, carry over to every engine.

## Make the test backend behave like production

The memory and SQLite backends support more than Meilisearch or Typesense do. A search that works in tests can still fail in production. Give the test backend `behave_like`, and it refuses what the production engine can't do:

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

The backend then offers only what both engines offer. A feature either emulates counts as emulated, and limits are the stricter of the two. A refusal that's only the imitated engine's says so: `'ranking.boost' is not supported by MeilisearchBackend, which search backend 'default' stands in for`, and the exception's `like` names that engine. The engine named is never connected to. When options change what the engine can do, pass them too: `{"BACKEND": "...PostgresBackend", "OPTIONS": {"fuzzy": True}}`.

## Check every search the project runs

`python manage.py sift check` builds the searches your project is known to run and asks each backend whether it would accept them. Nothing is sent. It checks:

- each index's text search, search profiles and autocomplete;
- every search form, empty and with text, including the admin's adjustments;
- every search view in your URLconf, as an anonymous visitor would get it: its form, filterset and `get_base_search()`;
- the console's search preview.

```bash
# In CI, with production's settings: each index checked on its real engines
DJANGO_SETTINGS_MODULE=project.settings.production python manage.py sift check

# Without production's settings: every backend checked as if it were that engine
python manage.py sift check --like sift.backends.elasticsearch.ElasticsearchBackend
```

Errors (`django_sift.E101`: a search the backend would refuse) make it exit non-zero. Warnings (`W101`, `W102`: an analyzer or a field language the engine ignores, or doesn't stem) are worth reading; `--strict` fails on them too. `python manage.py check` runs the same checks as system checks, tagged `search`.

## Test against the real engine

Neither `behave_like` nor `sift check` catches everything: an engine can accept a search and still rank or analyse text differently. Run some tests against the engine you use in production.

`python-sift[testing]` has pytest fixtures that start engines in containers (Docker or Podman) once per test run:

```python
# conftest.py
import pytest
import python_sift as sift

pytest_plugins = ["python_sift.testing.fixtures"]


@pytest.fixture
def meilisearch(meilisearch_url):
    sift.search_backends.configure(
        {
            "default": {
                "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
                "OPTIONS": {"url": meilisearch_url, "index_prefix": "test-"},
            }
        }
    )
    yield
    sift.search_backends.close_all()
```

The fixtures are `postgres_url`, `elasticsearch_url`, `opensearch_url`, `meilisearch_url`, `typesense_url` and `solr_url`. To use a service you already run, set `SIFT_TEST_<SERVICE>_URL`, for example `SIFT_TEST_MEILISEARCH_URL=http://localhost:7700`. `SIFT_CONTAINER_RUNTIME=docker` or `podman` picks a runtime.

On engines where writes become visible later (Elasticsearch, OpenSearch, Solr, Meilisearch), wait for them before searching:

```python
from python_sift import indexing

for result in indexing.update(ArticleIndex, [article]):
    result.wait()
```

With Django's PostgreSQL and SQLite backends, search writes run on Django's connection, so `TestCase` rollbacks undo them too.

## Next

- [Keeping indexes in sync](keeping-in-sync.md)
- [Conformance suite](../reference/conformance-suite.md): testing a backend
- [Management commands](../reference/management-commands.md)
