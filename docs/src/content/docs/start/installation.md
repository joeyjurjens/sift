---
title: Installation
description: Install sift with or without Django, and the client for your search engine.
---

sift needs Python 3.12 or later. Django projects need Django 5.2 or later.

## With Django

```bash
pip install django-sift
```

This includes the PostgreSQL and SQLite backends, which run on your Django database. For a search engine, add its extra:

```bash
pip install "django-sift[elasticsearch]"   # or opensearch, meilisearch, typesense, solr
```

Add the app and a backend to your settings:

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

On SQLite, use `django_sift.backends.sqlite.SQLiteBackend`. Then create sift's own tables (job history, synonyms, curations, analytics):

```bash
python manage.py migrate
```

### Optional extras

| Extra | Adds |
|---|---|
| `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr` | The engine's client |
| `drf` | Django REST Framework views |
| `filters` | django-filter support |

## Without Django

```bash
pip install "python-sift[meilisearch]"
```

| Extra | Adds |
|---|---|
| `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr` | The engine's client |
| `sql` | SQLAlchemy, for the PostgreSQL and SQLite backends. Install your database driver too, such as `psycopg`. |
| `sentence-transformers`, `openai` | Embedders for [vector search](../guides/vectors.md) |
| `testing` | The [conformance suite](../reference/conformance-suite.md) and service fixtures |

Configure the backends once at startup:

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

`configure()` takes the same shape as Django's `SEARCH_BACKENDS`. It also accepts a function that returns it.

## Engine versions

| Engine | Versions |
|---|---|
| Elasticsearch | 9 |
| OpenSearch | 2 and 3 |
| Meilisearch | 1.x |
| Typesense | 30 and later |
| Solr | 9, in SolrCloud mode |
| PostgreSQL | any supported version; `pg_trgm` for typo tolerance, `pgvector` for vectors |
| SQLite | a build with FTS5 (most have it) |

## Next

- [Quick start](quick-start.md)
- [Choosing a backend](choosing-a-backend.md)
- [Settings reference](../reference/settings.md)
