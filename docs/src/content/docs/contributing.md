---
title: Contributing
description: Work on sift itself - the code standard, the repository layout, running tests, and building these docs.
---

sift is a uv workspace with four packages in `packages/`: `python-sift`, `django-sift`, `django-sift-modelsearch` and `django-sift-wagtail`. The docs site is in `docs/`.

## The standard

### Every line earns its place

Code is there because it gives users something. Less code is better, but never at the cost of quality: a clear twenty lines beat a clever five. Features that cost more to maintain than they give are candidates to remove.

### Where things live

It must be obvious where to find something. A package holds one kind of thing, and its name says which: `backends/` holds the engines, not the machinery around them; `query/` holds what builds a search. A module named after a concept (`picking.py`) lives with the other modules of that concept, not at the top level because it was convenient. When a directory mixes kinds, split it.

### One concern per module and class

A class does one job. A method that's handy to have somewhere but belongs to another concern goes to that concern (a search class doesn't know the ORM; a form doesn't know an engine). The same for modules: one that serves two masters becomes two.

### Shared pieces instead of copies

Logic repeated in two places with the same meaning becomes one shared piece, named for what it does. Repetition that only looks alike (two things that will change for different reasons) stays separate. Abstractions come from real repetition, not from guessing at future needs.

### Abstractions

Inside the package, compose small pieces (has-a). Where users extend sift (indexes, forms, views, backends), use Django-style subclassing, since that's what Django developers expect. Things other packages own (languages, model extensions, look kinds, widgets) plug in through a small contract plus a registry, so indexes get support automatically.

### Typed properly

Everything is typed, and `ty check` passes without blanket ignores; a `ty: ignore` names its rule and says why when it isn't obvious. Public signatures use precise types: generics, `Self`, `Protocol`s for contracts, typed field expressions over strings. `Any` only where values are genuinely dynamic (documents, engine JSON). Users' type checkers catch their mistakes: `ArticleIndex.views >= "ten"` fails to type-check.

### Named properly

Names say what a thing is or does, in the domain's words: plain names (`Index`, `Search`, `Period`), no package name in identifiers, no abbreviations a reader must decode, no short aliases (`ArticleIndex.title`, never `A = ArticleIndex`). Examples in code, docstrings and help text span domains (shops, news, rentals, listings), not commerce only.

### Idiomatic Python

The code reads like good modern Python:
- `ruff` and `ruff format` clean.
- Plain data in `dataclass`es (frozen when it's a value), choices in `Enum`s, contracts as `Protocol`s.
- Comprehensions, context managers, `pathlib`, f-strings; the standard library before a dependency.
- Properties over getters and setters; no mutable defaults; explicit `__all__` where a package re-exports.
- Exceptions over sentinel return values for errors; `None` only for "not there".

### Sync and async

Every entry point that waits on the network or the database works in both: search, indexing, views, backends. The logic is written once; sync and async differ only at the edge that does the waiting, never in two copies of the logic. Both are tested. Where the waiting is spread through the logic, a step generator holds it once and yields what it waits on; `run()` and `arun()` in `python_sift.backends.base.steps` drive it by calling or awaiting.

### Fast

Searches make as few engine requests as their features need, and the docs say when a feature costs more. Pages and views make a bounded number of database queries (no N+1); admin configuration is read from the cached loader, not per request. Hot paths aren't left slow for convenience; slow paths are measured before they're optimised.

### Errors that help

An error says what's wrong and what to do about it ("`price` isn't sortable: declare it `sortable=True`"). It raises a specific class from `python_sift.exceptions` (or the Django package's own), so callers can catch what they mean. Problems that can be found before production are found by `sift check` or Django's system checks.

### Public and private

The public API is what a package exports from its `__init__` and what the docs show. Everything else may change freely and is named or placed as internal (a leading underscore for helpers, or an internal module). Public API gets the most care: consistent names and argument orders across packages, keyword-only options, and no leaking of internal types.

### Comments and docstrings

Docstrings and comments explain why, what's surprising, or what a caller must know; type hints say the rest. No RST roles (`:class:`), no section-divider comments (`# --- x ---`), no docstrings that restate the name and types.

### Admin and frontend

- Configurable in the admin first; code is the escape hatch.
- Every field an admin sees has a `help_text` that says what it does and what changes.
- Show what a setting will do before it's saved: previews, "try it".
- The console is sift's own views inside the admin's frame, plain JS and the host's CSS variables; no component libraries.
- Front-end JS supports both HTML-swap and JSON-render pages (`mode: "html" | "json"`).
- Accessible: the browser tests run axe on every console page.

### Tests

- Behaviour that must hold on every backend is in the shared conformance suite (`python_sift.testing`), run against each engine.
- A test's name is a sentence saying what holds.
- No test depends on another's order or leftovers: each sets up what it needs.
- Sync and async paths are both tested.

### Compatibility

Nothing is released, so nothing needs to stay compatible: rename, move and remove cleanly, without shims.

## Reviewing

A review checks the code against the standard, area by area (python-sift's query and core, the backends, Django's forms and views, the console, analytics, the modelsearch and Wagtail packages). It looks for, in order:

1. Correctness: bugs, and backends behaving differently where they shouldn't.
2. Structure: things in the wrong place, modules and classes with more than one concern.
3. Public API: consistency across packages, typing, naming; it's frozen at the first release.
4. Duplication and abstractions: copies that should be shared, abstractions that don't pay.
5. Value: code that doesn't earn its place.
6. Sync and async parity.
7. Performance: engine requests per search, database queries per page.
8. Tests: gaps, slow or order-dependent tests.
9. Everything else in the standard: naming, idioms, comments, errors.

Findings come as a list per area, each with where, what and a proposed fix; nothing changes until they're agreed. Security has its own audit.

## Package layout

Each directory holds one kind of thing; its name says which.

```
packages/
├── python-sift/sift/          the framework-agnostic core; must not import Django
│   ├── schema/            defining indexes: index.py (Index), fields.py, objects.py and
│   │                      periods.py (structured values), variants.py, attributes.py,
│   │                      dimensions.py, partitions.py, translations.py, embedders.py,
│   │                      grouping.py (value groups), names.py and paths.py
│   ├── query/             building searches: search.py (Search, SearchSpec), nodes.py (the
│   │                      query tree), facets.py, sorting.py, lookups.py, rewrite.py and the
│   │                      rewrites (synonyms, curation, stopwords), localize.py (languages and
│   │                      dimensions), matching.py and picking.py (nested fields), evaluate.py
│   │                      (filters checked in Python), profiles.py, catalogs.py, hybrid.py,
│   │                      multi.py and fusion.py, cursor.py, …
│   ├── text/              how text is analysed: analysis.py, normalizers.py, languages.py,
│   │                      words.py (sift's own word splitting)
│   ├── display/           how results and facet values show: highlight.py, looks.py, colours.py
│   ├── backends/          the engines: memory, elasticsearch, opensearch, solr, meilisearch,
│   │   │                  typesense, postgres, sqlite; esfamily/, sql/ and hosted/ are
│   │   │                  shared by engine families. An engine package splits by stage:
│   │   │                  values, schema, compiler, planning, results, backend
│   │   │                  (plus analysis where the engine takes analyzers)
│   │   └── base/          what every backend shares: base.py (BaseBackend), writes.py
│   │                      (WriteResult, rebuilds), health.py, features.py, compiler.py,
│   │                      handler.py (configured backends), steps.py (logic
│   │                      written once for sync and async), clients.py and loops.py (engine
│   │                      clients), cache.py, variants.py, vectors.py, facet_values.py
│   ├── results.py         Results, Hit, facet results (FacetResult, Bucket, Stats)
│   ├── indexing.py        update, rebuild, delete, clear (and async twins)
│   ├── params/            request parameters to a search, for any framework: base.py,
│   │                      filters.py, paging.py, declared.py (SearchParams)
│   ├── configuration.py   settings an admin layers over the code's indexes
│   ├── checks.py, registry.py, exceptions.py
│   └── testing/           the shared backend test suite: BackendConformance (__init__)
│                          composing a mixin per concern (text.py, filters.py, facets.py, …),
│                          base.py (fixtures, documents loaded once per class) and
│                          documents.py; services.py (containers) and fixtures.py (pytest)
└── django-sift/django_sift/
    ├── indexes.py         ModelIndex
    ├── forms/             search forms: fields.py, form.py (SearchForm), factories.py
    │                      (form_for, searchform_factory), managed.py (admin-adjusted forms)
    ├── views.py, searching.py, widgets.py   search pages and what every endpoint shares
    ├── indexing/          keeping indexes in step with the database: settings.py
    │                      (SEARCH_INDEXING), tracking.py, sync.py, outbox.py, batching.py,
    │                      tasks.py, jobs.py
    ├── configuration/     what the admin configures: reading it (__init__, loading.py's
    │                      VersionedLoader), changes/ (writing it, one module per kind of
    │                      setting), drift.py (code and documents drifting from it),
    │                      rewrites.py, looks.py, variants.py
    ├── analytics/         recording searches (__init__) and conversions.py
    ├── console/           the search console's pages (base.py: ConsoleBase, IndexPage);
    │                      api.py the editors' JSON, editors/ the editors inside pages,
    │                      previews/ what the bucket and value-group editors preview
    ├── admin/             Django admin registrations, and the console hosted in the admin
    ├── models/            the models, one module per concern
    ├── backends/          Django's connections for the SQL backends
    ├── contrib/           drf.py, filters.py
    ├── orm.py, cache.py, translations.py, throttling.py, checks.py
    └── apps.py, management/, templates/, migrations/, static/
```

A ruff rule bans Django imports anywhere in python-sift, and a test imports every python-sift module with Django blocked.

## Development

```bash
uv sync                                   # the whole workspace, editable
(cd packages/python-sift && uv run pytest)    # the core; starts containers as needed (Docker or Podman)
(cd packages/django-sift && uv run pytest)
(cd packages/django-sift && uv run pytest -m browser)  # sift.js in headless Chromium (once: uv run playwright install chromium)
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run tox                                # core, plus django-sift on every supported Django version
uv build --all-packages                   # the wheels
```

Integration tests start their services (e.g. PostgreSQL) with testcontainers, once per run. Docker and Podman both work; `SIFT_CONTAINER_RUNTIME=docker|podman` forces one. For a faster loop, start the services once and point the tests at them:

```bash
docker compose up -d     # or: podman compose up -d
export SIFT_TEST_POSTGRES_URL=postgresql://sift:sift@localhost:54329/sift
```

`SIFT_TEST_<SERVICE>_URL` works for each service (`POSTGRES`, `ELASTICSEARCH`, `OPENSEARCH`, `MEILISEARCH`, `TYPESENSE`, `SOLR`). `SIFT_TEST_ENGINE_EMBEDDING=1` also runs the tests of [embedding in the engine](guides/vectors.md#2-the-engine-embeds) on Meilisearch, Typesense and OpenSearch; they download small models, so they're off by default.

## The docs

The docs are a [Starlight](https://starlight.astro.build/) site in `docs/`. Pages are Markdown in `docs/src/content/docs/`, so they also read on GitHub. You need Node.js 22.23 or later (what Astro requires).

```bash
cd docs
npm install
npm run dev       # http://localhost:4321, reloads as you edit
npm run build     # the static site in docs/dist/; fails on broken links between pages
```

- Link to other pages by file, `[Facets](../guides/facets.md#buckets-named-ranges)`. The build turns these into site URLs and fails on links to pages that don't exist.
- Add a page to the sidebar in `docs/astro.config.mjs`.
- Lead each page with what the reader can do and a working example. End it with "Next" links.
- Python blocks are formatted by `uv run ruff format`, like the code. Check examples against the memory backend before you commit them.
