---
title: Quick start
description: Define an index, put documents in it and search it, in plain Python or in a Django project.
---

This page builds a search for news articles. The first part uses plain Python and the in-memory backend, so it runs without any setup. The second part does the same in a Django project and adds a search page.

Both parts use the same index fields and the same search API. If you use Django, you can skip to [Django](#django).

## Plain Python

Install `python-sift`:

```bash
pip install python-sift
```

### Define an index

An index is a class. Its fields describe what each document contains and what each field is used for:

```python
# search.py
import datetime as dt

import python_sift as sift

ARTICLES = [
    {
        "id": 1,
        "title": "A new climate policy for the city",
        "body": "The council voted on Tuesday.",
        "section": "politics",
        "published_at": dt.datetime(2026, 11, 3, 9, 0, tzinfo=dt.UTC),
    },
    {
        "id": 2,
        "title": "Climate scientists meet in Oslo",
        "body": "Researchers from forty countries attended.",
        "section": "science",
        "published_at": dt.datetime(2026, 11, 5, 14, 30, tzinfo=dt.UTC),
    },
]


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "articles"

    @classmethod
    def get_documents(cls):
        return ARTICLES
```

`TextField` holds text that people search in. `KeywordField` holds exact values such as a section name. `boost=3` makes a match in the title count three times as much as a match in the body.

The flags say what a field may be used for. `filterable` allows filters, `facetable` allows facets and `sortable` allows sorting. Using a field for something it wasn't declared for raises an error.

`get_documents()` returns the documents to index. They can be dicts, or objects with attributes named like the fields. Each document needs an `id`.

### Index the documents

Configure a backend and write the documents to it:

```python
from python_sift import indexing

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)

indexing.rebuild(ArticleIndex)
```

`indexing.rebuild()` reads every document from `get_documents()` and replaces the contents of the index with them.

The memory backend keeps documents in the Python process. It is meant for trying things out and for tests. To use a real engine, pass its backend to `configure()`, as shown in [Installation](installation.md#python). The index and the searches stay the same.

### Search

```python
results = (
    ArticleIndex.search("climate")
    .filter(ArticleIndex.section == "politics")
    .facet(ArticleIndex.section.terms())
    .execute()
)

results.total  # 1
for hit in results:
    print(hit.id, hit.score, hit.doc.title)
results.facets[ArticleIndex.section].buckets
# (Bucket(value='politics', count=1, selected=False),)
```

`ArticleIndex.search()` starts a search, and each method returns a new search. Nothing is sent to the backend until you call `.execute()`, so you can build a search in several steps.

Each hit has the document's `id`, its relevance `score` and the document itself as `hit.doc`. The facet counts the matching documents per section.

To turn query parameters into a search in Flask, FastAPI or another framework, see [Search APIs](../guides/apis.md).

## Django

You need `django-sift` installed and `SEARCH_BACKENDS` set, as described in [Installation](installation.md#django). The examples assume a `blog` app with an `Article` model.

### Define an index

Create a `sift.py` module in your app. django-sift imports it at startup, the way the admin imports `admin.py`.

```python
# blog/sift.py
import django_sift as sift

from .models import Article


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Article

    @classmethod
    def get_queryset(cls):
        return Article.objects.filter(status="published")
```

The fields are the same as in the plain Python example. Each field reads the model attribute with the same name. `get_queryset()` decides which articles are in the index. `@sift.register` lets django-sift find the index, so it can keep it up to date and show it in the admin.

### Index the articles

```bash
python manage.py sift rebuild
```

After this, saving or deleting an `Article` updates the index automatically.

### Search

The search API is the same as in [plain Python](#search). A model index also loads the model instances for the hits:

```python
from blog.sift import ArticleIndex

results = (
    ArticleIndex.search("climate")
    .filter(ArticleIndex.section == "politics")
    .facet(ArticleIndex.section.terms())
    .execute()
)

results.objects()  # the Article instances, in result order
```

### Add a search page

`searchform_factory()` generates a search form from the index. `SearchView` runs the search and renders a template:

```python
# blog/views.py
from django_sift.forms import searchform_factory
from django_sift.views import SearchView

from .sift import ArticleIndex


class ArticleSearchView(SearchView):
    form_class = searchform_factory(ArticleIndex)
    template_name = "blog/search.html"
```

```python
# blog/urls.py
from django.urls import path

from .views import ArticleSearchView

urlpatterns = [path("search/", ArticleSearchView.as_view(), name="search")]
```

The generated form has a text box named `q`. It also has a checkbox list for each facetable field, a minimum and maximum for each filterable number or date field, and a choice of sort order.

The template receives the form, the results, the hits and Django's pagination objects:

```jinja
{# blog/templates/blog/search.html #}
<form method="get">
  {{ form.q }}
  {% for field in form.facet_fields %}{{ field.as_field_group }}{% endfor %}
  <button>Search</button>
</form>

<p>{{ results.total }} articles</p>
{% for hit in hits %}
  <h2>{{ hit.doc.title }}</h2>
{% endfor %}

{% if page_obj.has_next %}
  <a href="?{{ request.GET.urlencode }}&page={{ page_obj.next_page_number }}">Next</a>
{% endif %}
```

Open `/search/?q=climate` to see the page. The Django admin now also has a **Sift** section, where you can see the index, rebuild it and try searches.

## See also

- [Defining an index](../guides/defining-an-index.md)
- [Searching](../guides/searching.md)
- [Search pages](../guides/search-pages.md) covers forms, views and templates in depth.
- [Choosing a backend](choosing-a-backend.md)
