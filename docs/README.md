# sift documentation

sift is search for Python with one typed API across engines: PostgreSQL, SQLite, Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, or an in-memory backend for tests. Django gets a full integration on top.

| Package | Import | Use it for |
|---|---|---|
| `py-sift` | `sift` | Any Python project. Fields, indexes, searching, every backend. |
| `django-sift` | `django_sift` | Django projects. Adds model indexes, automatic syncing, admin pages, forms, views, DRF and django-filter. `import django_sift as sift` includes everything from `sift`. |

## Start here

- **[Getting started](getting-started.md)**: a working search in a few minutes, with Django or without.

## Using sift

1. **[Defining indexes](indexes.md)**: what to index. Fields, their types, flags and options.
2. **[Keeping indexes up to date](indexing.md)**: writing, rebuilding and deleting documents.
3. **[Searching](searching.md)**: text, filters, sorting, paging, highlighting, boosts, collapsing, "did you mean", results, async.
4. **[Facets](searching.md#facets)**: value counts, multi-select, histograms, ranges, stats.
5. **[Vector and hybrid search](vectors.md)**
6. **[Several languages](languages.md)**: translated fields in one document, or an index per language; when to use which.
7. **[Customer catalogs](customer-catalogs.md)**: each customer its own products, on one shared index or an index per customer.
8. **[Values per customer group, warehouse or store](dimensions.md)**: prices per group, stock per warehouse, read in the customer's.
9. **[Relevance tuning](relevance.md)**: synonyms, stopwords, curations (pinned and hidden results), custom query rewriters.
10. **[Search parameters](search-params.md)**: turning request input into a safe search, in any framework.
11. **[Caching](caching.md)**
12. **[Security and limits](security.md)**

## Django

- **[Overview and setup](django/README.md)**: what django-sift adds, and its settings.
- **[Model indexes](django/models.md)**: indexes fed by models, related models, loading instances.
- **[PostgreSQL and SQLite in Django](django/database-backends.md)**: Django's connections and transactions, querysets in searches, native SQL.
- **[Keeping model indexes in sync](django/syncing.md)**: automatic syncing, the outbox, management commands.
- **[Forms, views, autocomplete and sift.js](django/forms-and-views.md)**
- **[Django REST Framework and django-filter](django/api.md)**
- **[Admin](django/admin.md)**: index management, the search sandbox, synonyms, curations, stopwords, analytics.
- **[Setting up with an assistant (MCP)](django/mcp.md)**: an MCP endpoint with OAuth, for Claude's connectors, Claude Code and other clients.
- **[Security](django/security.md)**: per-user restrictions, rate limiting, permissions.
- **[From django-modelsearch and Wagtail to sift](django/modelsearch-and-wagtail.md)**: switch the backend and Wagtail keeps working, then use sift itself, scoped by any queryset (`sift.in_queryset()`), then own the index.
- **[django-modelsearch](../packages/django-sift-modelsearch/README.md)** (django-sift-modelsearch): the backend, and indexes made from `search_fields`.
- **[Wagtail](../packages/django-sift-wagtail/README.md)** (django-sift-wagtail): on top of that, sift's console in Wagtail's admin and snippets searched without `search_fields`.

## Backends

- **[Choosing and configuring a backend](backends/README.md)**: options, and what each backend supports.
- **[Engine features and how to reach them](backends/engine-features.md)**: every notable engine feature, and whether it's in the API, an option, a `native()` hook, or not yet reachable.
- One page per backend, covering its options, what sift chooses by default (ranking, text analysis) and how to change it, and what's native, emulated or unsupported:
  - [PostgreSQL](backends/postgres.md)
  - [SQLite](backends/sqlite.md)
  - [Elasticsearch and OpenSearch](backends/elasticsearch.md)
  - [Meilisearch](backends/meilisearch.md)
  - [Typesense](backends/typesense.md)
  - [Solr](backends/solr.md)
  - [Memory](backends/memory.md)

## Reference and extending

- **[Settings](settings.md)**: every setting and option in one place.
- **[Escape hatches](escape-hatches.md)**: reaching each engine's native API.
- **[Writing a backend](writing-a-backend.md)**
- **[Contributing](contributing.md)**: repository layout, running tests.

## Concepts in one minute

- **Index:** a class describing documents: which fields they have and what each field is used for (searched, filtered, faceted, sorted). It doesn't depend on any engine.
- **Backend:** a configured engine, under an alias, like Django's `DATABASES`. An index lives on one or more backends.
- **Search:** an immutable builder, `ArticleIndex.search("text").filter(...).facet(...)`. It runs when you call `.execute()` (or `await .aexecute()`), on the index's first backend unless you pick another with `.using("alias")`.
- **Capabilities:** each backend declares what it supports. A search that needs something the backend can't do raises `UnsupportedFeature` before anything is sent. Nothing is silently ignored.
- **Native, emulated, unsupported:** sift uses each engine's own feature where there is one. Where there isn't, it emulates the feature when that can be done correctly, e.g. with extra queries. Otherwise the feature is unsupported on that backend, and the backend pages say so.
