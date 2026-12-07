---
title: Quick start
description: Define an index, put documents in it and search it, in plain Python.
---

This page builds a search for news articles in plain Python. It uses the in-memory backend, so it runs without any setup. In Django, see the [Django quick start](../django/quick-start.md).

## Install

Install `python-sift`:

```bash
pip install python-sift
```

## Define an index

An index is a class. Its fields describe what each document contains and what each field is used for:

```python title="search.py"
import datetime as dt

import python_sift as sift

ARTICLES = [
    {
        "id": 1,
        "title": "A new climate policy for the city",
        "body": "The council voted on Tuesday.",
        "section": "politics",
        "published_at": dt.datetime(2026, 11, 3, 9, 0, tzinfo=dt.UTC),
    },
    {
        "id": 2,
        "title": "Climate scientists meet in Oslo",
        "body": "Researchers from forty countries attended.",
        "section": "science",
        "published_at": dt.datetime(2026, 11, 5, 14, 30, tzinfo=dt.UTC),
    },
]


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "articles"

    @classmethod
    def get_documents(cls):
        return ARTICLES
```

`TextField` holds text that people search in. `KeywordField` holds exact values such as a section name. `boost=3` makes a match in the title count three times as much as a match in the body.

The flags say what a field may be used for. `filterable` allows filters, `facetable` allows facets and `sortable` allows sorting. Using a field for something it wasn't declared for raises an error.

`get_documents()` returns the documents to index. They can be dicts, or objects with attributes named like the fields. Each document needs an `id`.

## Index the documents

Configure a backend and write the documents to it:

```python title="search.py"
from python_sift import indexing

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)

indexing.rebuild(ArticleIndex)
```

`indexing.rebuild()` reads every document from `get_documents()` and replaces the contents of the index with them.

The memory backend keeps documents in the Python process. It is meant for trying things out and for tests. To use a real engine, pass its backend to `configure()`, as shown in [Installation](installation.mdx#configure-a-backend). The index and the searches stay the same.

## Search

```python title="search.py"
results = (
    ArticleIndex.search("climate")
    .filter(ArticleIndex.section == "politics")
    .facet(ArticleIndex.section.terms())
    .execute()
)

results.total  # 1
for hit in results:
    print(hit.id, hit.score, hit.doc.title)
results.facets[ArticleIndex.section].buckets
# (Bucket(value='politics', count=1, selected=False),)
```

`ArticleIndex.search()` starts a search, and each method returns a new search. Nothing is sent to the backend until you call `.execute()`, so you can build a search in several steps.

Each hit has the document's `id`, its relevance `score` and the document itself as `hit.doc`. The facet counts the matching documents per section.

## Next steps

- [Defining an index](../guides/defining-an-index.md) covers where documents and values come from.
- [Searching](../guides/searching.md) covers queries, filters, sorting and paging.
- [Search APIs](../guides/apis.md) turns query parameters into a search in Flask, FastAPI or another framework.
- [Choosing a backend](choosing-a-backend.md) helps you pick an engine for production.
