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

Here is an index of news articles. The example puts three articles in it and searches them, using the memory backend so it runs without a search engine:

```python
import datetime as dt

import python_sift as sift
from python_sift import indexing


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "articles"


articles = [
    {
        "id": 1,
        "title": "Climate policy after the summit",
        "body": "Leaders agreed on new targets.",
        "section": "politics",
        "published_at": dt.datetime(2026, 11, 20, tzinfo=dt.UTC),
    },
    {
        "id": 2,
        "title": "A greener city budget",
        "body": "The council's climate policy funds new parks.",
        "section": "local",
        "published_at": dt.datetime(2026, 11, 28, tzinfo=dt.UTC),
    },
    {
        "id": 3,
        "title": "Cup final ends in a draw",
        "body": "Extra time settled nothing.",
        "section": "sport",
        "published_at": dt.datetime(2026, 11, 30, tzinfo=dt.UTC),
    },
]

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)
indexing.rebuild(ArticleIndex, articles)

results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.published_at >= dt.datetime(2026, 11, 1, tzinfo=dt.UTC))
    .facet(ArticleIndex.section.terms())
    .execute()
)

for hit in results:
    print(hit.doc.title)
# Climate policy after the summit
# A greener city budget

for bucket in results.facets[ArticleIndex.section].buckets:
    print(bucket.value, bucket.count)
# local 1
# politics 1
```

The first article ranks higher because the words match in its title, which has `boost=3`. The sport article doesn't match the text, so it isn't in the results or the facet counts. The [Quick start](start/quick-start.md) goes through each step.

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

Start with the [Django quick start](django/quick-start.md).

## Wagtail

`django-sift-wagtail` makes sift the search backend for Wagtail. Your pages keep their `search_fields`. Wagtail's admin search, choosers, snippet listings and `Page.objects.search()` then run on sift, and the search console appears in Wagtail's admin.

Wagtail's search is built on django-modelsearch. `django-sift-modelsearch` runs django-modelsearch on sift, and you can also use it in Django projects without Wagtail. See [Wagtail and django-modelsearch](wagtail/setup.md).

## Packages

| Package | Import | Use it for |
|---|---|---|
| `python-sift` | `import python_sift as sift` | Any Python project |
| `django-sift` | `import django_sift as sift` | Django projects |
| `django-sift-modelsearch` | `django_sift_modelsearch` | Running django-modelsearch on sift |
| `django-sift-wagtail` | `django_sift_wagtail` | Wagtail sites |

`django_sift` contains everything in `python_sift`, plus `ModelIndex` and `in_queryset`. Its submodules work the same way, so `sift.schema.translations` and `sift.query.cursor` are available through it. django-sift's own `backends`, `checks`, `configuration` and `indexing` modules contain everything the core modules of the same name do, so `sift.indexing.update()` is the same call with either import.

sift is in early development. The API may still change. The [changelog](https://github.com/joeyjurjens/sift/blob/master/CHANGELOG.md) lists what each release contains.

## How these docs are organised

The pages under Start here, Indexes, Searching and Production cover the core library and work without Django. The Django and Wagtail sections cover what those packages add. Each core page links to the Django page that covers the same topic in Django.

The docs are also available as plain text for language models and coding agents, following the [llms.txt](https://llmstxt.org/) convention:

- [llms.txt](https://joeyjurjens.github.io/sift/llms.txt) lists the sets below.
- [llms-full.txt](https://joeyjurjens.github.io/sift/llms-full.txt) holds every page, and [llms-small.txt](https://joeyjurjens.github.io/sift/llms-small.txt) a shorter version.
- Each set has its own file: [core library](https://joeyjurjens.github.io/sift/_llms-txt/core-library.txt), [Django](https://joeyjurjens.github.io/sift/_llms-txt/django.txt), [Wagtail and django-modelsearch](https://joeyjurjens.github.io/sift/_llms-txt/wagtail-and-django-modelsearch.txt) and [reference](https://joeyjurjens.github.io/sift/_llms-txt/reference.txt).

## See also

- [Installation](start/installation.mdx)
- [Quick start](start/quick-start.md) and [Django quick start](django/quick-start.md)
- [Choosing a backend](start/choosing-a-backend.md)
