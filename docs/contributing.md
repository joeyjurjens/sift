# Contributing

## Package layout

```
packages/
├── py-sift/sift/          the framework-agnostic core; must not import Django
│   ├── fields.py          field types: typed query references and document values
│   ├── index.py           Index: what gets indexed, from what source
│   ├── registry.py        registered indexes
│   ├── query/             building searches
│   │   ├── search.py      Search, the immutable builder, and SearchSpec
│   │   ├── nodes.py       the query tree: text, filters, boolean logic, vectors
│   │   ├── lookups.py     Q() and keyword lookups (field__gte=...)
│   │   ├── facets.py      terms and histogram facets, buckets
│   │   ├── sorting.py     Sort and score
│   │   ├── rewrite.py     the query rewrite pipeline
│   │   ├── synonyms.py, curation.py   rewrites for synonyms and pinned/hidden results
│   │   └── hybrid.py      hybrid search by reciprocal rank fusion
│   ├── results.py         Results, Hit, facet results
│   ├── indexing.py        update, rebuild, delete, clear
│   ├── backends/
│   │   ├── base.py, compiler.py, features.py, handler.py   the backend contract
│   │   ├── cache.py, highlight.py, vectors.py              shared machinery
│   │   ├── memory.py, elasticsearch.py, opensearch.py, meilisearch.py, typesense.py
│   │   ├── postgres.py, sqlite.py   SQL backends, built on SQLAlchemy Core
│   │   ├── sql/           what they share: connection.py (SqlConnection, EngineConnection), base.py
│   │   ├── esfamily/      shared by Elasticsearch and OpenSearch
│   │   └── hosted.py      value helpers shared by Meilisearch and Typesense
│   └── testing/           the shared backend test suite, container services, pytest fixtures
└── django-sift/django_sift/
    ├── indexes.py         ModelIndex
    ├── backends/          connection.py (Django's connections for the SQL backends), postgres.py, sqlite.py
    ├── tracking.py, throttle.py, outbox.py, tasks.py, jobs.py   keeping indexes in sync
    ├── cache.py           result caching on Django's cache framework
    ├── rewrites.py        admin-managed synonyms and curations
    ├── forms.py, views.py search forms and views
    ├── admin/             the admin: index pages, sandbox, synonyms, curations
    ├── contrib/           drf.py, filters.py
    └── apps.py, checks.py, models.py, management/, templates/, migrations/, static/
```

A ruff rule bans Django imports anywhere in py-sift, and a test imports every py-sift module with Django blocked.

## Development

```bash
uv sync                                   # the whole workspace, editable
(cd packages/py-sift && uv run pytest)    # the core; starts containers as needed (Docker or Podman)
(cd packages/django-sift && uv run pytest)
(cd packages/django-sift && uv run pytest -m browser)  # sift.js in headless Chromium (once: uv run playwright install chromium)
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run tox                                # core, plus django-sift on every supported Django version
uv build --all-packages                   # both wheels
```

Integration tests start their services (e.g. PostgreSQL) with testcontainers, once per run. Docker and Podman both work; `SIFT_CONTAINER_RUNTIME=docker|podman` forces one. For a faster loop, start the services once and point the tests at them:

```bash
docker compose up -d     # or: podman compose up -d
export SIFT_TEST_POSTGRES_URL=postgresql://sift:sift@localhost:54329/sift
```

`SIFT_TEST_<SERVICE>_URL` works for each service (`POSTGRES`, `ELASTICSEARCH`, `OPENSEARCH`, `MEILISEARCH`, `TYPESENSE`, `SOLR`). `SIFT_TEST_ENGINE_EMBEDDING=1` also runs the tests of [embedding in the engine](vectors.md#embedding-in-the-engine) on Meilisearch, Typesense and OpenSearch; they download small models, so they're off by default.

See [`docs/plan.md`](design/plan.md) for the architecture and roadmap, and [`docs/research.md`](design/research.md) for the engine comparison behind it.

