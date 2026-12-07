---
title: Installation
description: Install sift for plain Python, Django or Wagtail, along with the client for your search engine.
---

This page covers installing sift and configuring a backend. sift needs Python 3.12 or later.

## Python

Install `python-sift` with the extra for your search engine:

```bash
pip install "python-sift[meilisearch]"
```

The core package has no dependencies of its own. Each engine's client comes with an extra:

| Extra | Adds |
|---|---|
| `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr` | The engine's client |
| `sql` | SQLAlchemy, for the PostgreSQL and SQLite backends. Install your database driver as well, such as `psycopg`. |
| `sentence-transformers`, `openai` | Embedders for [vector search](../guides/vectors.md) |
| `testing` | The [conformance suite](../reference/conformance-suite.md) and service fixtures |

Configure the backends once when your application starts:

```python
import python_sift as sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
        },
    }
)
```

Each key is an alias for a backend. Indexes use the `default` alias unless they name another one. `configure()` also accepts a function that returns this dictionary.

The PostgreSQL and SQLite backends take a SQLAlchemy URL, such as `{"url": "postgresql+psycopg://localhost/app"}`, or an `engine` you created yourself.

## Django

Django projects need Django 5.2 or later. Install `django-sift`:

```bash
pip install django-sift
```

This includes the PostgreSQL and SQLite backends, which run on your Django database. To use a search engine, add its extra:

```bash
pip install "django-sift[elasticsearch]"
```

| Extra | Adds |
|---|---|
| `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr` | The engine's client |
| `drf` | Django REST Framework views |
| `filters` | django-filter support |

Add the app and a backend to your settings. `SEARCH_BACKENDS` has the same shape as the dictionary passed to `configure()` above:

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_sift",
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
    },
}
```

The `database` option names one of your `DATABASES`. On SQLite, use `django_sift.backends.sqlite.SQLiteBackend`. For a search engine, use the backend from `python_sift.backends`, for example `python_sift.backends.meilisearch.MeilisearchBackend`.

django-sift has its own tables for job history, synonyms and curations. The optional [analytics app](../guides/analytics.md) has tables of its own. Create them with:

```bash
python manage.py migrate
```

All settings are listed in the [settings reference](../reference/settings.md).

## Wagtail

Wagtail sites need Wagtail 7.4 or later. Install `django-sift-wagtail`, which also installs `django-sift` and `django-sift-modelsearch`:

```bash
pip install django-sift-wagtail
```

Then follow the Django steps above, and add the Wagtail apps and backend:

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
    "django_sift_wagtail",
]

WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

For django-modelsearch without Wagtail, install `django-sift-modelsearch` instead. [Wagtail and django-modelsearch](../guides/wagtail.md) covers both setups.

## Engine versions

| Engine | Versions |
|---|---|
| Elasticsearch | 9 |
| OpenSearch | 2 and 3 |
| Meilisearch | 1.x |
| Typesense | 30 and later |
| Solr | 9, in SolrCloud mode |
| PostgreSQL | Any supported version. Typo tolerance needs `pg_trgm`, and vectors need `pgvector`. |
| SQLite | A build with FTS5, which most builds include |
