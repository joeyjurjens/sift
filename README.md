# sift

sift is a search library for Python, Django and Wagtail. You define an index as a class and query it with the same API on Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL or SQLite.

It supports full-text search, filters, facets, sorting, highlighting, autocomplete, synonyms, and vector and hybrid search. If a search uses something the backend can't do, sift raises an error instead of returning different results.

> sift is in early development. The API may still change.

## Python

```bash
pip install "python-sift[meilisearch]"
```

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

Each engine's client is an extra: `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr`, and `sql` for PostgreSQL and SQLite.

## Django

```bash
pip install django-sift
```

django-sift indexes your models and keeps the index up to date when they're saved or deleted. It also has search forms and views, a JavaScript helper for live filtering, Django REST Framework and django-filter support, and a search console in the Django admin for synonyms, pinned results, relevance and analytics. The PostgreSQL and SQLite backends run on your Django database, so you can start without a search engine.

```python
# shop/sift.py
import django_sift as sift

from .models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    brand = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        model = Product
```

See the [Django quick start](https://joeyjurjens.github.io/sift/django/quick-start/).

## Wagtail

```bash
pip install django-sift-wagtail
```

django-sift-wagtail makes sift the search backend for Wagtail. Your pages keep their `search_fields`, and Wagtail's admin search, choosers, snippet listings and `Page.objects.search()` run on sift. The search console shows up in Wagtail's admin.

```python
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

For Django projects that use django-modelsearch without Wagtail, install `django-sift-modelsearch`. See [Wagtail and django-modelsearch](https://joeyjurjens.github.io/sift/wagtail/setup/).

## Documentation

The documentation is at [joeyjurjens.github.io/sift](https://joeyjurjens.github.io/sift/). Good places to start:

- [Installation](https://joeyjurjens.github.io/sift/start/installation/)
- [Quick start](https://joeyjurjens.github.io/sift/start/quick-start/), or the [Django quick start](https://joeyjurjens.github.io/sift/django/quick-start/)
- [Choosing a backend](https://joeyjurjens.github.io/sift/start/choosing-a-backend/)
- [Features per backend](https://joeyjurjens.github.io/sift/reference/backends/)

For language models and coding agents, the docs are also available as [llms.txt](https://joeyjurjens.github.io/sift/llms.txt). The [changelog](CHANGELOG.md) lists what each release contains.

The [demo](demo) is a Django shop and a Wagtail site that use sift.

## License

[MIT](LICENSE)
