---
title: Contributing
description: The code standard, how reviews work, the repository layout, running the tests, and building the docs.
---

This page is for people working on sift itself. It covers the code standard, how code is reviewed, where things live, and how to run the tests and build the docs.

sift is a uv workspace with four packages in `packages/`: `python-sift`, `django-sift`, `django-sift-modelsearch` and `django-sift-wagtail`. The docs site is in `docs/`.

## The code standard

### Value

Code is only there when it gives users something. Less code is better, but not at the cost of quality. Twenty clear lines are better than five clever ones. A feature that costs more to maintain than it gives is a candidate for removal.

### Where things live

It must be obvious where to find something. A package holds one kind of thing, and its name says which. For example, `backends/` holds the engines and not the machinery around them, and `query/` holds what builds a search.

A module named after a concept, such as `picking.py`, lives with the other modules of that concept. It doesn't go at the top level because that was convenient. When a directory mixes kinds of things, split it.

### One concern per module and class

A class does one job. A method that would be handy to have on a class, but belongs to another concern, goes to that concern. For example, a search class doesn't know about the ORM, and a form doesn't know about an engine.

The same applies to modules. A module that serves two concerns becomes two modules.

### Shared code instead of copies

When the same logic with the same meaning appears in two places, it becomes one shared piece, named for what it does. Code that only looks alike, because it will change for different reasons, stays separate.

Abstractions come from real repetition, not from guesses about future needs.

### Abstractions

Inside a package, compose small pieces (has-a).

Where users extend sift, such as indexes, forms, views and backends, use Django-style subclassing. That's what Django developers expect.

Things that other packages own, such as languages, model extensions, look kinds and widgets, plug in through a small contract and a registry. Indexes then support them automatically.

### Types

Everything is typed. `ty check` passes without blanket ignores. A `ty: ignore` names its rule, and says why when the reason isn't obvious.

Public signatures use precise types: generics, `Self`, `Protocol`s for contracts, and typed field expressions rather than strings. Use `Any` only where values are genuinely dynamic, such as documents and engine JSON.

Users' type checkers should catch their mistakes. For example, `ArticleIndex.views >= "ten"` fails to type-check.

### Names

A name says what a thing is or does, in the words of the domain. Use plain names such as `Index`, `Search` and `Period`. Don't put the package name in identifiers. Don't use abbreviations that a reader must decode.

Don't create short aliases. Write `ArticleIndex.title`, never `A = ArticleIndex`.

Examples in code, docstrings and help text come from many domains, such as shops, news, rentals and listings, not only from commerce.

### Idiomatic Python

The code reads like good modern Python:

- `ruff check` and `ruff format` report nothing.
- Plain data goes in `dataclass`es, frozen when the data is a value. Choices are `Enum`s. Contracts are `Protocol`s.
- Use comprehensions, context managers, `pathlib` and f-strings. Prefer the standard library to a new dependency.
- Use properties rather than getters and setters. Don't use mutable default arguments. Set `__all__` explicitly where a package re-exports names.
- Raise exceptions for errors rather than returning sentinel values. Return `None` only to mean "not there".

### Sync and async

Every entry point that waits on the network or the database works both sync and async. This covers searching, indexing, views and backends.

The logic is written once. Sync and async differ only at the edge that does the waiting, never in two copies of the logic. Both paths are tested.

Where the waiting is spread through the logic, a step generator holds the logic once and yields what it waits on. `run()` and `arun()` in `python_sift.backends.base.steps` drive the generator, by calling or by awaiting.

### Performance

A search makes only as many engine requests as its features need. The docs say when a feature costs extra requests.

Pages and views make a bounded number of database queries, with no N+1 queries. Admin configuration is read from the cached loader, not on every request.

Hot paths aren't left slow for convenience. Slow paths are measured before they are optimised.

### Errors

An error says what's wrong and what to do about it. For example: "`price` isn't sortable: declare it `sortable=True`".

An error raises a specific class from `python_sift.exceptions`, or from the Django package's own exceptions, so callers can catch exactly what they mean.

Problems that can be found before production are found by `sift check` or by Django's system checks.

### Public and private API

The public API is what a package exports from its `__init__` and what the docs show. Everything else may change freely. It is named or placed as internal, with a leading underscore for helpers, or in an internal module.

The public API gets the most care. Names and argument orders are consistent across packages. Options are keyword-only. Internal types don't leak into it.

### Comments and docstrings

Docstrings and comments explain why, point out what's surprising, or say what a caller must know. Type hints say the rest.

Don't use RST roles such as `:class:`. Don't write section-divider comments such as `# --- x ---`. Don't write docstrings that only restate the name and types.

### Admin and frontend

- Features are configurable in the admin first. Code is the escape hatch.
- Every field that an admin sees has a `help_text`, which says what the field does and what changes when it is set.
- The admin shows what a setting will do before it is saved, with previews and "try it" controls.
- The search console is sift's own views inside the admin's frame. It uses plain JavaScript and the host's CSS variables, and no component libraries.
- Front-end JavaScript supports both pages that swap HTML and pages that render JSON (`mode: "html" | "json"`).
- The console is accessible. The browser tests run axe on every console page.

### Tests

- Behaviour that must hold on every backend goes in the shared conformance suite, `python_sift.testing`, which runs against each engine.
- A test's name is a sentence that says what holds.
- No test depends on the order of other tests, or on what they leave behind. Each test sets up what it needs.
- Both the sync and the async paths are tested.

### Compatibility

Nothing has been released yet, so nothing needs to stay compatible. Rename, move and remove things cleanly, without compatibility shims.

## Reviewing

A review checks the code against the standard, one area at a time. The areas are python-sift's query and core, the backends, Django's forms and views, the console, analytics, and the modelsearch and Wagtail packages.

A review looks for these, in this order:

1. Correctness: bugs, and backends that behave differently where they shouldn't.
2. Structure: things in the wrong place, and modules or classes with more than one concern.
3. Public API: consistency across packages, typing and naming. The public API is frozen at the first release.
4. Duplication and abstractions: copies that should be shared, and abstractions that don't pay for themselves.
5. Value: code that isn't worth keeping.
6. Parity between sync and async.
7. Performance: engine requests per search, and database queries per page.
8. Tests: gaps, and tests that are slow or depend on order.
9. Everything else in the standard: naming, idioms, comments and errors.

The findings are a list per area. Each finding says where the problem is, what it is, and a proposed fix. Nothing changes until the findings are agreed. Security has its own audit.

## Package layout

Each directory holds one kind of thing, and its name says which.

```
packages/
├── python-sift/python_sift/   the framework-agnostic core; must not import Django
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
│   ├── relevance.py       relevance cases, reports and comparisons
│   └── testing/           the shared backend test suite: BackendConformance (__init__)
│                          composing a mixin per concern (text.py, filters.py, facets.py, …),
│                          base.py (fixtures, documents loaded once per class) and
│                          documents.py; services.py (containers) and fixtures.py (the pytest
│                          plugin: search_backends and the engine fixtures)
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
    ├── suggestions/       the list under a search box: definition.py (what it shows),
    │                      searches.py (the searches it suggests), dropdown.py (putting it together)
    ├── signals.py, thumbnails.py, clients.py, coordination.py
    ├── console/           the search console's pages (base.py: ConsoleBase, IndexPage);
    │                      api.py the editors' JSON, editors/ the editors inside pages,
    │                      previews/ what the bucket, value-group and variant editors
    │                      preview, search_preview.py the search preview page
    ├── admin/             Django admin registrations, and the console hosted in the admin
    ├── models/            the models, one module per concern
    ├── backends/          Django's connections for the SQL backends
    ├── contrib/           drf.py, filters.py, and analytics/ (an installable app:
    │                      recording, conversions, Insights, its own migration)
    ├── testing/           reset_search() and SearchTestMixin for projects' tests, and the
    │                      pytest fixture (fixtures.py)
    ├── orm.py, cache.py, translations.py, throttling.py, checks.py
    └── apps.py, management/, templates/, migrations/, static/
```

python-sift must not import Django. A ruff rule bans Django imports anywhere in python-sift, and a test imports every python-sift module with Django blocked.

## Development

Install the whole workspace in editable mode:

```bash
uv sync
```

`scripts/check.sh` runs every check below in turn, one engine at a time, and prints a summary. Run it before you push. `scripts/check.sh --fast` leaves out the engines, tox and the docs build.

These commands run the tests and checks one by one:

| Command | Does |
|---|---|
| `uv run pytest -m "not containers"` in `packages/python-sift` | Runs the core's tests that need no engine, in about 10 seconds. This is the fast loop while you work. |
| `uv run pytest` in `packages/python-sift` | Runs all of the core's tests. Starts the engines it needs in containers. |
| `uv run pytest tests/test_meilisearch.py` in `packages/python-sift` | Runs one engine's tests. Run the engines one at a time, as `scripts/check.sh` does. |
| `uv run pytest` in `packages/django-sift` | Runs django-sift's tests. |
| `uv run pytest -m browser` in `packages/django-sift` | Tests sift.js and the console in headless Chromium. Install the browser once with `uv run playwright install chromium`. |
| `uv run pytest` in `packages/django-sift-modelsearch` | Runs the modelsearch package's tests. |
| `uv run pytest` in `packages/django-sift-wagtail` | Runs the Wagtail package's tests. |
| `uv run ruff check .`, `uv run ruff format --check .` | Lint and check formatting. |
| `uv run ty check` | Type-checks the workspace. |
| `uv run tox` | Runs the core's tests, django-sift's tests on every supported Django version, and the modelsearch and Wagtail packages' tests. `uv run tox -e django52` and `uv run tox -e siftwagtail74` run the oldest supported versions. |
| `uv build --all-packages` | Builds the wheels. |

The tests run in random order, with pytest-randomly. A failure that depends on the order prints the seed at the top of the run. Repeat that order with `--randomly-seed=<seed>`, or switch the shuffling off with `-p no:randomly`.

The integration tests start their services, such as PostgreSQL, with testcontainers, once per test run. Docker and Podman both work. To force one, set `SIFT_CONTAINER_RUNTIME` to `docker` or `podman`. The first run downloads each engine's image, which takes a while. With Podman, give the VM 6 to 8 GB of memory (stop it, then `podman machine set --memory 8192`), since Elasticsearch, OpenSearch and Solr each want about a gigabyte. Without a container runtime the engine tests are skipped, and with `CI` set they fail.

For a faster loop, start the services once with the repository's `compose.yaml`, and point the tests at them:

```bash
docker compose up -d     # or: podman compose up -d
export SIFT_TEST_POSTGRES_URL=postgresql://sift:sift@localhost:54329/sift
```

`SIFT_TEST_<SERVICE>_URL` works for each service: `POSTGRES`, `ELASTICSEARCH`, `OPENSEARCH`, `MEILISEARCH`, `TYPESENSE` and `SOLR`.

The tests of [embedding in the engine](guides/vectors.md#2-the-engine-embeds), on Meilisearch, Typesense and OpenSearch, download small models, so they are off by default. Set `SIFT_TEST_ENGINE_EMBEDDING=1` to run them.

## The docs

The docs are a [Starlight](https://starlight.astro.build/) site in `docs/`. The pages are Markdown files in `docs/src/content/docs/`, so they can also be read on GitHub. Building the site needs Node.js 22.23 or later, as Astro requires.

```bash
cd docs
npm ci
npm run dev       # serves http://localhost:4321 and reloads as you edit
npm run build     # builds the static site in docs/dist/
```

Link to other pages by their file, such as `[Facets](../guides/facets.md#buckets-named-ranges)`. The build turns these links into site URLs, and fails on links to pages that don't exist.

To add a page to the sidebar, edit `docs/astro.config.mjs`.

Pages under `start/`, `guides/` and `extending/` are about the core library. Their examples use `import python_sift as sift` and no Django, with at most one short link to the Django page on the same topic. Django goes in `django/` and `reference/django/`, and Wagtail and django-modelsearch in `wagtail/`. Each Python example that uses `sift.` shows its import, or has a file title such as ```` ```python title="blog/sift.py" ````.

The build also writes `llms.txt` and its sets with the `starlight-llms-txt` plugin. When you add a section, add its pages to a set in `docs/astro.config.mjs`.

Start each page with a sentence or two about what it covers, then show working examples. Where it helps, end the page with a "See also" list of related pages.

Python code blocks are formatted with `uv run ruff format`, like the code. Check examples on the memory backend before you commit them.
