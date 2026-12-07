# Django

django-sift builds on py-sift: everything in the core docs works the same, and `import django_sift as sift` gives you all of `sift`. What it adds:

| Page | Covers |
|---|---|
| [Model indexes](models.md) | `ModelIndex`: indexes fed by a model, `get_queryset()`, related models, `results.objects()` |
| [Keeping model indexes in sync](syncing.md) | automatic syncing on save and delete, its modes, batching, the outbox, management commands |
| [Forms, views, autocomplete and sift.js](forms-and-views.md) | search pages and JSON endpoints |
| [Django REST Framework and django-filter](api.md) | API views, pagination, filter backends |
| [Admin](admin.md) | index management, the search preview, synonyms, stopwords, curations, analytics |
| [Security](security.md) | rate limiting, per-user restrictions in views, the search preview permission, signed cursors |
| [PostgreSQL and SQLite in Django](database-backends.md) | how the database backends run on Django's connections (SQLAlchemy only builds the SQL), filtering with querysets, native SQL |

## Setup

```bash
pip install django-sift  # plus [elasticsearch], [opensearch], [meilisearch] or [typesense]
```

```python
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

```bash
python manage.py migrate  # sift's tables: jobs, outbox, synonyms, curations, stopwords, analytics
```

- **Backends** are configured in `SEARCH_BACKENDS`, shaped like `DATABASES`; see [Backends](../backends/README.md).
- **The PostgreSQL and SQLite backends** in `django_sift.backends` run on a Django database connection: `OPTIONS["database"]`, default `"default"`. Search writes join Django transactions, and queries show up in `connection.queries` and the debug toolbar.
- **The search engine backends** (`sift.backends.elasticsearch`, ...) are the same classes as without Django.

## Where indexes live

Put indexes in a `sift.py` module of your app and decorate them with `@sift.register`. django-sift imports every app's `sift.py` at startup, as the admin does with `admin.py`. Registered indexes are what the admin, the management commands and automatic syncing work with.

## Other settings

- **`SEARCH_INDEXING`** sets how model changes are synced; see [Keeping model indexes in sync](syncing.md).
- **`SEARCH_THROTTLE`** sets rate limits for the views; see [Security](security.md).
- **`SEARCH_ANALYTICS`** records what visitors search for; see [Admin](admin.md#search-analytics).
- **A backend's `CACHE`** setting stores results in one of Django's `CACHES` (`"ALIAS"`, default `"default"`); see [Caching](../caching.md).
- **`SECRET_KEY`** signs pagination cursors.

All of them are listed in [Settings](../settings.md). `manage.py check` reports configuration problems, such as a PostgreSQL backend pointed at a SQLite database; `manage.py check --deploy` also asks each engine whether it answers.

## Async

Async views (`AsyncSearchView`, `AsyncSearchJsonView`, `AsyncAutocompleteView`) use `aexecute()`.
- **Elasticsearch and OpenSearch** use their native async clients.
- **The PostgreSQL and SQLite backends** run on Django's database thread, through `sync_to_async`.
- **`await results.aobjects()`** loads model instances with Django's async ORM.
