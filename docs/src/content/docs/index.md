---
title: What is sift
description: An introduction to sift, a search library for Python with optional Django and Wagtail packages.
---

sift is a search library for Python. You define an index as a class, put documents in it, and search it. The same index and the same searches work on each of these backends:

| Backend | Runs on |
|---|---|
| PostgreSQL, SQLite | Your existing database |
| Elasticsearch, OpenSearch | A search cluster |
| Meilisearch | A Meilisearch server |
| Typesense | A Typesense server |
| Solr | Solr in SolrCloud mode |
| Memory | The Python process, for tests |

Here is an index of news articles and a search on it:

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

## The core library

The core package is `python-sift`. It has no dependency on Django and works in any Python project.

It supports full-text search, filters, facets, sorting, geo search, highlighting, autocomplete, synonyms, pinned results, and vector and hybrid search. These work the same way on every backend. To move to another engine, you change the backend configuration. The indexes and searches stay as they are.

Not every engine can do everything. Each backend declares which features it supports. If a search needs a feature the backend lacks, sift raises `UnsupportedFeature` before it sends anything to the engine. You get an error instead of different results.

Fields are typed. A field only has the methods that make sense for its type, so a type checker rejects `ArticleIndex.title > 3` before the code runs.

You can still use what is specific to an engine. Fields take engine settings, backends have hooks into the native request, and the engine's own client is available. See [Engine features](guides/engine-features.md).

## Django

`django-sift` builds on the core package for Django projects. It adds:

- `ModelIndex`, an index whose documents come from a model.
- Automatic updates of the index when objects are saved or deleted.
- PostgreSQL and SQLite backends that run on your Django database.
- Search forms and views, with facets, ranges, sorting and pagination.
- `sift.js`, a small script for live search pages and autocomplete.
- Django REST Framework and django-filter support.
- A search console in the Django admin. There you rebuild indexes, try searches, edit synonyms and pinned results, and see what visitors search for.

## Wagtail

`django-sift-wagtail` makes sift the search backend for Wagtail. Your pages keep their `search_fields`. Wagtail's admin search, choosers, snippet listings and `Page.objects.search()` then run on sift, and the search console appears in Wagtail's admin.

Wagtail's search is built on django-modelsearch. `django-sift-modelsearch` runs django-modelsearch on sift, and you can also use it in Django projects without Wagtail. See [Wagtail and django-modelsearch](guides/wagtail.md).

## Packages

| Package | Import | Use it for |
|---|---|---|
| `python-sift` | `import python_sift as sift` | Any Python project |
| `django-sift` | `import django_sift as sift` | Django projects |
| `django-sift-modelsearch` | `django_sift_modelsearch` | Running django-modelsearch on sift |
| `django-sift-wagtail` | `django_sift_wagtail` | Wagtail sites |

`django_sift` contains everything in `python_sift`, plus `ModelIndex` and `in_queryset`. Its submodules work the same way, so `sift.schema.translations` and `sift.query.cursor` are available through it.

There is one exception. django-sift has its own `backends`, `checks`, `configuration` and `indexing` modules, and those names refer to the Django versions. To use the core version of one of them in a Django project, import it from `python_sift`:

```python
from python_sift import indexing
```

sift is in early development. The API may still change.

## See also

- [Installation](start/installation.md)
- [Quick start](start/quick-start.md)
- [Choosing a backend](start/choosing-a-backend.md)
