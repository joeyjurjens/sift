---
title: Choosing a backend
description: How to pick the search engine or database that sift runs on.
---

A backend is the engine or database that stores an index and runs its searches. This page helps you pick one, and shows how to use several.

A good default is to start with the database you already have and move to a search engine when you need what it adds. Your indexes and searches don't change when you switch. Only the backend configuration does.

| If you need | Use |
|---|---|
| Search in a site on PostgreSQL, without running another service | PostgreSQL |
| A small site, a prototype, or development on SQLite | SQLite |
| Typo-tolerant search-as-you-type with little tuning | Meilisearch or Typesense |
| Large indexes, custom text analysis, or the richest query language | Elasticsearch or OpenSearch |
| Search on a Solr installation you already run | Solr |
| Unit tests | Memory |

## Trade-offs

| Backend | Good at | Watch out for |
|---|---|---|
| PostgreSQL | No extra service. Writes join your transactions. Stemming for many languages. | Ranking is simpler than BM25. Facets and geo filters are SQL scans. Without `pg_trgm`, typo tolerance checks the vocabulary. |
| SQLite | Real full-text search (FTS5) in a file | No typo tolerance. Filters scan rows. |
| Elasticsearch, OpenSearch | Scale, analyzers per field, every feature native | You run a cluster. Writes become visible after a refresh, about a second later. |
| Meilisearch | Fast and typo-tolerant with little tuning | One query string per search, so there are no `a \| b` text queries. Paging stops at 1,000 hits by default. No `boost()`, and at most 5 conditions in `boost_if()`. Writes are asynchronous tasks. |
| Typesense | Like Meilisearch, with native pinning and grouping | Position cursors. At most 250 hits per page. Boosts order equally good matches, with at most 5 conditions and one value. |
| Solr | Mature, with native multi-select facets, boosts and vectors | Needs SolrCloud. Writes become visible after a commit, 1 second by default. |
| Memory | Predictable, no setup | Works in one process only and keeps nothing after it exits. |

[Features per backend](../reference/backends/index.md) lists what each backend does natively, what it emulates and what it can't do.

## Using more than one backend

An index can live on several backends. Writes go to all of them. Searches use the first one, unless you pick another with `.using()`.

Configure each backend under its own alias:

```python
import python_sift as sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {"url": "postgresql+psycopg://localhost/app"},
        },
        "site": {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
        },
    }
)
```

Then list the aliases in the index's `Meta.backends`:

```python
import python_sift as sift


class ArticleIndex(sift.Index):
    title = sift.TextField()

    class Meta:
        name = "articles"
        backends = ("site", "default")


ArticleIndex.search("climate")  # on Meilisearch
ArticleIndex.search("climate").using("default")  # on PostgreSQL
```

In Django, the same dictionary goes in the `SEARCH_BACKENDS` setting. See [Installation](installation.mdx#configure-a-backend).

## Developing on one backend and running on another

Production might run Meilisearch while you develop on SQLite. In that case, set `behave_like` on the SQLite backend. It then refuses every search that Meilisearch can't run, so these mistakes show up in development and tests:

```python
import python_sift as sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {
                "url": "sqlite:///search.db",
                "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend",
            },
        },
    }
)
```

See [Testing your search](../guides/testing.md#make-the-test-backend-behave-like-production) for more. In Django, `manage.py sift check --like` checks every search your project runs against an engine, without connecting to it. See [Testing in Django](../django/testing.md#check-every-search-the-project-runs).

## See also

- [Features per backend](../reference/backends/index.md)
- [Configuration reference](../reference/configuration.md)
