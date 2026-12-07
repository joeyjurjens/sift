# django-sift-modelsearch

django-sift-modelsearch runs [django-modelsearch](https://github.com/kaedroho/django-modelsearch) on [sift](https://joeyjurjens.github.io/sift/), a search library for Python. Your models keep their `search_fields`, and `Model.objects.search()` and `autocomplete()` run on any of sift's backends: Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL or SQLite.

sift makes an index for each model from its `search_fields`. Those indexes work with sift's search console, so you can manage synonyms, pinned results and relevance in the admin. You can also search them with sift's own API, with facets, forms and views. sift's analytics records the searches made through those views, not `Model.objects.search()` calls.

Wagtail's search is built on django-modelsearch. For Wagtail sites, install [django-sift-wagtail](https://pypi.org/project/django-sift-wagtail/), which includes this package.

## Installation

```bash
pip install django-sift-modelsearch
```

Add the apps and backends to your settings:

```python
INSTALLED_APPS = [
    # ...
    "modelsearch",
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700"},
    }
}

MODELSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then build the indexes with `python manage.py rebuild_modelsearch_index`.

## Example

Searches you already have keep working:

```python
Product.objects.search("kettle")
```

To use sift's API on the same index, get it with `index_of()`:

```python
import django_sift as sift
from django_sift_modelsearch.indexes import index_of

ProductIndex = index_of(Product)
results = (
    ProductIndex.search("kettle")
    .filter(sift.in_queryset(Product.objects.filter(brand__name="Acme")))
    .execute()
)
```

## Documentation

[Setup and how it works](https://joeyjurjens.github.io/sift/wagtail/setup/) explains how `search_fields` map to sift fields and how searches run, and [Taking over indexes](https://joeyjurjens.github.io/sift/wagtail/taking-over/) how to take over an index in code. The full documentation is at [joeyjurjens.github.io/sift](https://joeyjurjens.github.io/sift/). For language models and coding agents, the docs are also available as [llms.txt](https://joeyjurjens.github.io/sift/llms.txt). The [Wagtail and django-modelsearch set](https://joeyjurjens.github.io/sift/_llms-txt/wagtail-and-django-modelsearch.txt) holds the pages about this package.
