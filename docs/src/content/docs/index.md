---
title: What is sift
description: Search for Python and Django with one typed API across search engines and databases.
---

sift is a search library for Python. You describe what to index in a class, and search it with one API on any of these backends:

- PostgreSQL and SQLite, in the database you already have
- Elasticsearch and OpenSearch
- Meilisearch
- Typesense
- Solr
- memory, for tests

```python
import python_sift as sift


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "articles"


results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.published_at >= last_month)
    .facet(ArticleIndex.section.terms())
    .execute()
)
```

## What problem it solves

Search code usually ends up tied to one engine. Its query language leaks into views, forms and tests, and moving to another engine means rewriting all of it. sift puts one API in front of every engine:

- **The same search runs everywhere.** Text, filters, facets, sorting, geo, vectors, highlighting, synonyms and pinned results work the same on every backend. You switch engines in settings.
- **Nothing is silently ignored.** Each backend declares what it can do. A search that needs something its backend can't do raises `UnsupportedFeature` before anything is sent.
- **Typed.** Fields only offer what makes sense for them. `ArticleIndex.title > 3` fails in your type checker, not in production.
- **The engine stays reachable.** Per-field engine settings, hooks into the native request, and the raw client are there when you need them.

## What you get with Django

`django-sift` builds on the core package:

- Indexes fed by a model, kept in sync when objects are saved or deleted.
- Search forms and views, with facets, ranges, sorting and pagination.
- `sift.js`, a small script for live search pages and autocomplete.
- A search console in the Django admin: rebuild indexes, try searches, edit synonyms and pinned results, see what visitors search for.
- Django REST Framework and django-filter support.
- Wagtail and django-modelsearch support, as separate packages.

## Packages

| Package | Import | Use it for |
|---|---|---|
| `python-sift` | `python_sift` | Any Python project (`import python_sift as sift`) |
| `django-sift` | `django_sift` | Django projects. `import django_sift as sift` gives you everything in `python_sift` plus `ModelIndex` and `in_queryset`, and python_sift's modules (`sift.schema.translations`, `sift.query.cursor`). `backends`, `checks`, `configuration` and `indexing` are django-sift's own modules there; import python_sift's with `from python_sift import indexing`. |
| `django-sift-modelsearch` | `django_sift_modelsearch` | Running django-modelsearch (and so Wagtail's search) on sift |
| `django-sift-wagtail` | `django_sift_wagtail` | The search console in Wagtail's admin, and Wagtail locales |

sift is in early development. The API may still change.

## Next

- [Installation](start/installation.md)
- [Quick start](start/quick-start.md): a working search in a few minutes
- [Choosing a backend](start/choosing-a-backend.md)
