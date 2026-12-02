# sift

Search for Python with one typed API across engines: PostgreSQL, SQLite, Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, or in memory. Django gets a full integration on top: model indexes that stay in sync, admin pages, forms, views, DRF and django-filter.

> **Status:** early development. The API may still change.

| Package | Import | For |
|---|---|---|
| [`py-sift`](packages/py-sift) | `sift` | any Python project |
| [`django-sift`](packages/django-sift) | `django_sift` | Django projects (includes `py-sift`) |

```python
import django_sift as sift  # without Django: import sift


@sift.register
class ArticleIndex(sift.ModelIndex):  # without Django: sift.Index
    title = sift.TextField(boost=3)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Article


results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.published_at >= last_month)
    .facet(ArticleIndex.category.terms(multi=True))
    .highlight(ArticleIndex.body, snippets=True)
    .execute()
)
for hit in results:
    print(hit.doc.title, hit.highlights["body"])
```

## Why sift

- **One API, any engine.** Text, filters, facets, geo, vectors, highlighting, synonyms and pinned results work the same way on every backend. Swap engines in settings, or run several at once.
- **Nothing silently ignored.** Each backend declares what it supports. A search that needs something its backend can't do fails before it's sent, with the reason, and the [docs](docs/backends/README.md) say what's native, emulated or unsupported where.
- **The engine stays reachable.** Engine-specific settings per field (analyzers, locales), native request hooks, and raw clients.
- **Typed.** Fields only offer operations that make sense for them, results are typed per index, and your type checker catches mistakes.
- **Safe with request input.** Declared parameters only, typed conversion, size limits, signed cursors, escaped highlights, per-user restrictions in one place, and optional rate limits.
- **Admin-first on Django.** Rebuild indexes, try searches, manage synonyms, stopwords and curations, and see what visitors search for and don't find.

## Documentation

**[Read the docs](docs/README.md)**. To begin, see [Getting started](docs/getting-started.md), with or without Django.

| | |
|---|---|
| Using sift | [Indexes](docs/indexes.md) · [Keeping them up to date](docs/indexing.md) · [Searching](docs/searching.md) · [Vectors](docs/vectors.md) · [Relevance tuning](docs/relevance.md) · [Search parameters](docs/search-params.md) · [Caching](docs/caching.md) · [Security](docs/security.md) |
| Django | [Forms, views, sift.js](docs/django/forms-and-views.md) · [DRF and django-filter](docs/django/api.md) · [Admin](docs/django/admin.md) · [MCP server](docs/django/mcp.md) |
| Backends | [Overview and support table](docs/backends/README.md) · [PostgreSQL](docs/backends/postgres.md) · [SQLite](docs/backends/sqlite.md) · [Elasticsearch / OpenSearch](docs/backends/elasticsearch.md) · [Meilisearch](docs/backends/meilisearch.md) · [Typesense](docs/backends/typesense.md) · [Solr](docs/backends/solr.md) · [Memory](docs/backends/memory.md) |
| Reference | [Settings](docs/settings.md) · [Escape hatches](docs/escape-hatches.md) · [Writing a backend](docs/writing-a-backend.md) · [Contributing](docs/contributing.md) |

## License

MIT
