# Changelog

All notable changes to sift's packages are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the packages use [Semantic Versioning](https://semver.org/). The four packages are released together, with the same version.

## [Unreleased]

### 0.1.0

The first release. It contains four packages, which need Python 3.12 or later.

#### python-sift

- Indexes declared as classes, with typed fields, flags, variants, object and nested fields, periods, attributes added through configuration, partitions, translations and dimensions.
- Backends for Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL, SQLite and memory, behind one search API. Each backend declares its features, and a search that needs a missing one raises `UnsupportedFeature` before anything is sent. What sift emulates takes a small, fixed number of requests, however many documents match.
- Full-text search, filters, sorting, page and cursor paging, snapshots on Elasticsearch and OpenSearch, highlighting, facets with multi-select, ranges, histograms and stats, autocomplete, "did you mean", collapsing, more like this, geo search, and vector and hybrid search.
- Relevance tools: field boosts, search profiles, ranking boosts, synonyms, stopwords and curations.
- `python_sift.indexing` for writes, atomic rebuilds and `refresh()` for background workers, with sync and async versions of everything.
- `SearchParams` for turning request parameters into a search in any framework, a result cache, `behave_like` for testing against the limits of another engine, a pytest plugin with engine fixtures, and the backend conformance suite.

#### django-sift

- `ModelIndex`, automatic updates when models change, with on-commit, inline and task modes, and PostgreSQL and SQLite backends on Django's database.
- Search forms and views, `sift.js` for live search and autocomplete, Django REST Framework and django-filter support, and `in_queryset()` for scoping searches with a queryset.
- A search console in the Django admin for jobs, fields, search pages, relevance, curations and analyzers, and the optional analytics app.
- `manage.py sift`, system checks, rate limiting and test helpers.

#### django-sift-modelsearch and django-sift-wagtail

- A django-modelsearch backend that runs on sift, building indexes from `search_fields`.
- Wagtail's search, choosers and listings on sift, the search console in Wagtail's admin, viewsets that search with sift, and Wagtail's locales as a translation source.

[Unreleased]: https://github.com/joeyjurjens/sift/commits/master
