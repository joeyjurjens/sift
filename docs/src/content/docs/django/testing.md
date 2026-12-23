---
title: Testing in Django
description: Test settings for django-sift, resetting state between tests, and checking every search the project runs with sift check.
---

This page covers what Django adds to [Testing your search](../guides/testing.md): test settings that write changes during `save()`, resetting sift's state between tests, and `manage.py sift check`. The memory backend, `behave_like` and the engine fixtures work as described there.

## Test settings

Set the memory backend in your test settings, and write index changes as part of `save()`:

```python title="settings/test.py"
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

## Resetting state between tests

sift keeps some state in the process between tests: the backends (the memory backend keeps its documents on the backend), the admin's rules and settings as last loaded, batches of writes waiting for their `batch_window`, and cached results. `django_sift.testing.reset_search()` puts all of it back. Call it around each test with `SearchTestMixin`, put before `TestCase`:

```python
from django.test import TestCase

from django_sift.testing import SearchTestMixin


class ArticleSearchTests(SearchTestMixin, TestCase): ...
```

With pytest, request the `reset_search` fixture. django-sift registers it with pytest, so it needs no `pytest_plugins`:

```python title="conftest.py"
import pytest


@pytest.fixture(autouse=True)
def fresh_search(reset_search):
    pass
```

`reset_search()` invalidates the cached results of registered indexes. It doesn't clear sift's throttle counters, which live in Django's cache. Use a local-memory cache in tests and clear it if your tests send many requests to throttled views.

## Changing settings in a test

Search rules and field settings saved in the admin, or through their models, apply at once in the test that saved them, also inside `TestCase`'s transaction.

Changing `SEARCH_BACKENDS` with `override_settings`, or pytest-django's `settings` fixture, closes the backends, so the next search uses the new settings.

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

The command exits with a non-zero status when it finds errors. Error `django_sift.E101` means a backend would refuse a search. Warnings, such as `W101` and `W102`, point at field settings the engine ignores. Pass `--strict` to fail on warnings too. See [System checks](../reference/django/system-checks.md) for every check.

`python manage.py check` runs the same checks as Django system checks, tagged `search`.

## PostgreSQL and SQLite

Django's PostgreSQL and SQLite backends write to the search table on Django's own database connection. The transaction that `TestCase` rolls back after each test therefore undoes the search writes too.

## See also

- [Testing relevance](../guides/testing-relevance.md), to compare search configurations on the same queries

- [Testing your search](../guides/testing.md)
- [Troubleshooting](../troubleshooting.md)
- [Management commands](../reference/django/management-commands.md)
