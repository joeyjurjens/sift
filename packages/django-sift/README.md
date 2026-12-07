# django-sift

Django integration for [py-sift](https://pypi.org/project/py-sift/):
backend-agnostic search with:

- model indexes
- automatic change tracking, with batching, a transactional outbox and retries
- admin pages: index management, a search preview, synonyms and curations
- forms and class-based views, sync and async
- Django REST Framework and django-filter support
- PostgreSQL and SQLite backends on your existing database

```python
import django_sift as sift


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    category = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        model = Article
```

Install: `pip install django-sift` (extras: `elasticsearch`, `opensearch`,
`meilisearch`, `typesense`, `solr`, `drf`, `filters`), then add `"django_sift"` to
`INSTALLED_APPS`.

See the [documentation](https://github.com/joeyjurjens/django-sift/blob/master/docs/src/content/docs/index.md), starting with [Quick start](https://github.com/joeyjurjens/django-sift/blob/master/docs/src/content/docs/start/quick-start.md).
