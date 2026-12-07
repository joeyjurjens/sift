# django-sift

django-sift is the Django integration for [sift](https://joeyjurjens.github.io/sift/), a search library for Python. It indexes your models and updates the index when they're saved or deleted.

It also has search forms and views, Django REST Framework and django-filter support, and a search console in the Django admin for synonyms, pinned results and analytics. The PostgreSQL and SQLite backends run on your Django database, so you can start without a search engine. Elasticsearch, OpenSearch, Meilisearch, Typesense and Solr are supported too.

## Installation

```bash
pip install django-sift
```

To use a search engine, add its extra, such as `django-sift[meilisearch]`. The other extras are `elasticsearch`, `opensearch`, `typesense`, `solr`, `drf` and `filters`.

Add the app and a backend to your settings, then run `python manage.py migrate`:

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
    },
}
```

## Example

```python
# blog/sift.py
import django_sift as sift

from .models import Article


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    category = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        model = Article
```

Run `python manage.py sift rebuild` to fill the index, then search it:

```python
results = ArticleIndex.search("climate").facet(ArticleIndex.category.terms()).execute()
results.objects()  # the Article instances
```

## Documentation

See the [documentation](https://joeyjurjens.github.io/sift/), starting with the [Django quick start](https://joeyjurjens.github.io/sift/django/quick-start/). For language models and coding agents, the docs are also available as [llms.txt](https://joeyjurjens.github.io/sift/llms.txt). The [Django set](https://joeyjurjens.github.io/sift/_llms-txt/django.txt) holds the pages about this package.
