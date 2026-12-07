# sift

A search library for Python. You define an index as a class and query it with the same API on Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL or SQLite.

> Early development. The API may still change.

```python
import python_sift as sift
from python_sift import indexing


class ProductIndex(sift.Index):
    title = sift.TextField(boost=3)
    brand = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        name = "products"


sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend"}}
)
indexing.rebuild(ProductIndex, products)

results = (
    ProductIndex.search("running shoes")
    .filter(ProductIndex.price <= 120)
    .facet(ProductIndex.brand.terms())
    .execute()
)
```

It supports full-text search, filters, facets, sorting, highlighting, autocomplete, synonyms, vector and hybrid search. If a search uses something the backend can't do, it raises an error instead of returning different results.

## Install

```bash
pip install "python-sift[meilisearch]"
```

Extras: `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr`, and `sql` for PostgreSQL and SQLite (install your database driver too).

## Django and Wagtail

These are optional packages on top of the core:

| Package | Adds |
|---|---|
| [`django-sift`](packages/django-sift) | Indexes for models that stay in sync, search forms and views, DRF and django-filter support, and a search console in the admin |
| [`django-sift-modelsearch`](packages/django-sift-modelsearch) | A django-modelsearch backend, so `Model.objects.search()` runs on sift |
| [`django-sift-wagtail`](packages/django-sift-wagtail) | Wagtail's search on sift, and the search console in Wagtail's admin |

## Documentation

[joeyjurjens.github.io/sift](https://joeyjurjens.github.io/sift/). Start with the [quick start](docs/src/content/docs/start/quick-start.md) or [choosing a backend](docs/src/content/docs/start/choosing-a-backend.md).

The [demo](demo) is a Django shop and a Wagtail site running on sift.

## License

[MIT](LICENSE)
