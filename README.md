# sift

Search for Python and Django with one typed API on PostgreSQL, SQLite, Elasticsearch, OpenSearch, Meilisearch, Typesense and Solr.

> **Status:** early development. The API may still change.

```python
import django_sift as sift  # without Django: import sift


@sift.register
class ArticleIndex(sift.ModelIndex):  # without Django: sift.Index
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Article


results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.published_at >= last_month)
    .facet(ArticleIndex.section.terms(multi=True))
    .highlight(ArticleIndex.body, snippets=True)
    .execute()
)
```

- **One API on every engine.** Switch engines in settings; your indexes and searches stay the same.
- **Nothing silently ignored.** A search that needs something its backend can't do fails before it's sent, with the reason.
- **Typed.** Fields only offer what makes sense for them, so your type checker catches mistakes.
- **Django built in.** Model indexes that stay in sync, search forms and views, `sift.js`, DRF, django-filter, Wagtail, and a search console in the admin.

## Documentation

Start with [What is sift](docs/src/content/docs/index.md) and the [Quick start](docs/src/content/docs/start/quick-start.md).

| | |
|---|---|
| Start here | [Installation](docs/src/content/docs/start/installation.md) · [Quick start](docs/src/content/docs/start/quick-start.md) · [Choosing a backend](docs/src/content/docs/start/choosing-a-backend.md) |
| Guides | [Defining an index](docs/src/content/docs/guides/defining-an-index.md) · [Searching](docs/src/content/docs/guides/searching.md) · [Facets](docs/src/content/docs/guides/facets.md) · [Search pages](docs/src/content/docs/guides/search-pages.md) · [Relevance](docs/src/content/docs/guides/relevance.md) · [Vectors](docs/src/content/docs/guides/vectors.md) |
| Reference | [Settings](docs/src/content/docs/reference/settings.md) · [Search API](docs/src/content/docs/reference/search-api.md) · [Features per backend](docs/src/content/docs/reference/backends/index.md) |

The docs are a Starlight site in [`docs/`](docs/). To read them locally: `cd docs && npm install && npm run dev`.

## Packages

| Package | Import | For |
|---|---|---|
| [`py-sift`](packages/py-sift) | `sift` | Any Python project |
| [`django-sift`](packages/django-sift) | `django_sift` | Django projects (includes `py-sift`) |
| [`django-sift-modelsearch`](packages/django-sift-modelsearch) | `django_sift_modelsearch` | django-modelsearch on sift |
| [`django-sift-wagtail`](packages/django-sift-wagtail) | `django_sift_wagtail` | Wagtail on sift |

## Contributing

See [Contributing](docs/src/content/docs/contributing.md).

## License

MIT
