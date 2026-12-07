# sift

**Faceted search for Django and Wagtail, on the engine you choose.** One typed API over Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL full-text search and SQLite FTS5. It comes with search pages, filters, autocomplete, synonyms and merchandising that your team runs from the Django admin. The core works without Django too: FastAPI, Flask or plain Python.

> **Status:** early development. The API may still change before the first release.

```python
import django_sift as sift


@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    description = sift.TextField()
    brand = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, sortable=True, facetable=True)

    class Meta:
        model = Product


results = (
    ProductIndex.search("running shoes")
    .filter(ProductIndex.price <= 120)
    .facet(ProductIndex.brand.terms(multi=True), ProductIndex.price.stats())
    .highlight(ProductIndex.description)
    .execute()
)
```

Switch `SEARCH_BACKENDS` from SQLite to Meilisearch, Elasticsearch or Typesense, and that code stays the same.

## Why sift

- **One API on every search engine.** Indexes, queries, facets and tests don't depend on the engine. Start on the PostgreSQL or SQLite database you already have, and move to a search engine when you need one.
- **Nothing silently ignored.** If a search needs something its engine can't do, it fails before it's sent and says why. Tests on the in-memory backend can refuse whatever production's engine would.
- **Typed.** Fields only offer what makes sense for them (`price.ranges()`, `brand.terms()`, `published.histogram()`), so your editor and type checker catch mistakes.
- **Django built in.** Model indexes that stay in sync on save (on commit, inline, as background tasks or through an outbox), search forms and class-based views, `sift.js` for live filtering, Django REST Framework, django-filter and async views.
- **Run from the admin.** A search console in the Django or Wagtail admin: index status and rebuilds, facets and search pages, field boosts, synonyms, stopwords, pinned and hidden results, redirects, a search preview, and search analytics with click and conversion tracking.

## Wagtail and django-modelsearch

sift is a search backend for [Wagtail](https://wagtail.org) and [django-modelsearch](https://github.com/kaedroho/django-modelsearch). Keep your `search_fields`: Wagtail's admin search, choosers, snippet listings and `Page.objects.live().search(q)` then run on sift, on any of its engines. The search console appears in Wagtail's admin, and when you outgrow `search_fields`, you can export the index sift made and own it as code. Works with Wagtail 7.4 LTS and later.

```python
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

See [Wagtail and django-modelsearch](docs/src/content/docs/guides/wagtail.md).

## What's in it

| | |
|---|---|
| Searching | full-text search with stemming and stopwords per language, typo tolerance, phrase and prefix matching, highlighting, spelling suggestions, autocomplete, "more like this" |
| Faceted search | terms, ranges, histograms, date periods and stats; multi-select facets with correct counts; facets on nested objects |
| Relevance | field boosts, search profiles, popularity and recency boosts, synonyms, curations (pinned, hidden and redirected results) |
| Vector search | vector fields, nearest-neighbour and hybrid search, with your embedder or the engine's |
| More | cursor pagination, multi-index search, translations per locale, per-customer data, result caching, sync and async APIs |

## Backends

| Backend | Use it when |
|---|---|
| PostgreSQL | you want search without running another service |
| SQLite (FTS5) | development, small sites and tests |
| Elasticsearch / OpenSearch | large indexes and heavy aggregations |
| Meilisearch | you want fast, typo-tolerant search with little setup |
| Typesense | the same, with native vector and hybrid search |
| Solr | you already run Solr |
| memory | tests, standing in for production's engine |

Every backend passes the same conformance suite. See [Choosing a backend](docs/src/content/docs/start/choosing-a-backend.md) and [Features per backend](docs/src/content/docs/reference/backends/index.md).

## Install

```bash
pip install django-sift              # Django
pip install django-sift-wagtail      # Wagtail
pip install python-sift                  # plain Python: FastAPI, Flask, scripts
```

Engine clients are extras, e.g. `pip install "django-sift[meilisearch]"`. Then follow the [Quick start](docs/src/content/docs/start/quick-start.md).

## Packages

| Package | Import | For |
|---|---|---|
| [`python-sift`](packages/python-sift) | `python_sift` | Any Python project: `import python_sift as sift` |
| [`django-sift`](packages/django-sift) | `django_sift` | Django projects (includes `python-sift`) |
| [`django-sift-modelsearch`](packages/django-sift-modelsearch) | `django_sift_modelsearch` | django-modelsearch on sift |
| [`django-sift-wagtail`](packages/django-sift-wagtail) | `django_sift_wagtail` | Wagtail on sift |

## Documentation

Read it at **[joeyjurjens.github.io/sift](https://joeyjurjens.github.io/sift/)**, or browse the Markdown here:

| | |
|---|---|
| Start here | [What is sift](docs/src/content/docs/index.md) · [Installation](docs/src/content/docs/start/installation.md) · [Quick start](docs/src/content/docs/start/quick-start.md) · [Choosing a backend](docs/src/content/docs/start/choosing-a-backend.md) |
| Guides | [Defining an index](docs/src/content/docs/guides/defining-an-index.md) · [Searching](docs/src/content/docs/guides/searching.md) · [Facets](docs/src/content/docs/guides/facets.md) · [Search pages](docs/src/content/docs/guides/search-pages.md) · [Relevance](docs/src/content/docs/guides/relevance.md) · [Vectors](docs/src/content/docs/guides/vectors.md) · [Wagtail](docs/src/content/docs/guides/wagtail.md) · [Search console](docs/src/content/docs/guides/search-console.md) |
| Reference | [Settings](docs/src/content/docs/reference/settings.md) · [Search API](docs/src/content/docs/reference/search-api.md) · [Features per backend](docs/src/content/docs/reference/backends/index.md) |

To run the docs site locally: `cd docs && npm install && npm run dev`, then open http://localhost:4321/sift/.

## Demo

[`demo/`](demo) is a shop and a Wagtail journal running on sift, with faceted search pages, autocomplete, the DRF API and the search console. See its [README](demo/README.md).

## Contributing

See [Contributing](docs/src/content/docs/contributing.md).

## How it was made

sift was written with [Claude](https://claude.com/claude-code), Anthropic's AI model, directed and reviewed by its maintainer. Every commit says so.

## License

[MIT](LICENSE)
