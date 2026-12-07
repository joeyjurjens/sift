---
title: Choosing a backend
description: Which search engine or database to run sift on.
---

Start with the database you have. Move to a search engine when you need what it adds. Your indexes and searches don't change when you switch; only `SEARCH_BACKENDS` does.

| If you need | Use |
|---|---|
| Search in a Django site on PostgreSQL, without another service | **PostgreSQL** |
| A small site, a prototype, or development on SQLite | **SQLite** |
| Typo-tolerant search-as-you-type with little tuning | **Meilisearch** or **Typesense** |
| Large indexes, custom text analysis, the richest query language | **Elasticsearch** or **OpenSearch** |
| You already run Solr | **Solr** |
| Unit tests | **Memory** |

## Trade-offs

| Backend | Good at | Watch out for |
|---|---|---|
| PostgreSQL | No extra service. Writes join your transactions. Stemming for many languages. | Ranking is simpler than BM25. Facets and geo are SQL scans, fine into the hundreds of thousands of documents. Typo tolerance needs `pg_trgm`. |
| SQLite | Real full-text search (FTS5) in a file | No typo tolerance. Filters scan rows. |
| Elasticsearch, OpenSearch | Scale, analyzers per field, everything native | A cluster to run. Writes are visible after a refresh (about a second). |
| Meilisearch | Fast, typo-tolerant, little tuning | One query string per search, so no `a \| b` text queries and no `boost()`. Paging stops at 1,000 hits by default. Writes are asynchronous tasks. |
| Typesense | Like Meilisearch, with native pinning and grouping | No cursors. At most 250 hits per page. No `boost()`. |
| Solr | Mature, native multi-select facets, boosts, vectors | Needs SolrCloud. Writes are visible after a commit (1 second by default). |
| Memory | Predictable, no setup | One process, no persistence |

The full list of what each backend does natively, emulates, or can't do is in [Features per backend](../reference/backends/index.md).

## Use more than one

An index can live on several backends. Writes go to all of them; searches use the first unless you pick another with `.using()`:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
    },
    "site": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
    },
}
```

```python
class ArticleIndex(sift.ModelIndex):
    ...

    class Meta:
        model = Article
        backends = ("site", "default")


ArticleIndex.search("climate")  # on Meilisearch
ArticleIndex.search("climate").using("default")  # on PostgreSQL
```

## Develop on one, run on another

If production runs Meilisearch but you develop on SQLite, tell the SQLite backend to refuse what Meilisearch can't do. Mistakes then show up in development and tests:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {
            "database": "default",
            "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend",
        },
    },
}
```

`python manage.py sift check --like sift.backends.meilisearch.MeilisearchBackend` checks the searches your project runs against an engine without connecting to it. See [Testing your search](../guides/testing.md).

## Next

- [Features per backend](../reference/backends/index.md)
- [Defining an index](../guides/defining-an-index.md)
- [Settings reference](../reference/settings.md)
