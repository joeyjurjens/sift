---
title: Quick start
description: Index a model, search it, and serve a search page with facets.
---

This page builds a search for a blog's articles: an index, a search with a filter and a facet, and a search page. It takes about five minutes. If you don't use Django, skip to [Without Django](#without-django).

You need `django-sift` installed and `SEARCH_BACKENDS` set; see [Installation](installation.md).

## 1. Define an index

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

Each field reads the model attribute with the same name. `boost=3` makes a match in the title count three times as much as one in the body. The flags say what each field is used for: `filterable` for filters, `facetable` for facets, `sortable` for sorting.

`get_queryset()` decides which articles are in the index.

## 2. Index your articles

```bash
python manage.py sift rebuild
```

From now on, saving or deleting an `Article` updates the index.

## 3. Search

```python
from blog.sift import ArticleIndex

results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.section == "politics")
    .facet(ArticleIndex.section.terms())
    .execute()
)

results.total  # how many articles matched
for hit in results:
    print(hit.id, hit.score, hit.doc.title)
results.objects()  # the Article instances, in result order
results.facets[ArticleIndex.section].buckets  # Bucket(value, count, selected)
```

A search does nothing until `.execute()`. Every method returns a new search, so you can build one in steps.

## 4. Add a search page

Generate a form from the index and use the view:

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

The form has a text box `q`, a checkbox list per facetable field, a minimum and maximum per filterable number or date field, and a sort choice. The template gets the form, the results and Django's pagination objects:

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

Open `/search/?q=climate`. The admin now also has a **Sift** section, where you can see the index, rebuild it and try searches.

## Without Django

The same in plain Python, for holiday rentals. Configure a backend, define an index with a `get_documents()` method, and write documents with `python_sift.indexing`:

```python
import python_sift as sift
from python_sift import indexing

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)


class RentalIndex(sift.Index):
    title = sift.TextField(boost=3)
    description = sift.TextField()
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "rentals"

    @classmethod
    def get_documents(cls):
        return [
            {
                "id": 1,
                "title": "Seaside cottage",
                "description": "Quiet, by the sea",
                "kind": "cottage",
                "price": 120,
            },
            {
                "id": 2,
                "title": "Forest cabin",
                "description": "A fireplace and trees",
                "kind": "cabin",
                "price": 90,
            },
        ]


indexing.rebuild(RentalIndex)

results = (
    RentalIndex.search("cottage")
    .filter(RentalIndex.price <= 200)
    .facet(RentalIndex.kind.terms())
    .execute()
)
for hit in results:
    print(hit.id, hit.doc.title, hit.doc.price)
```

Documents can be dicts or objects with attributes named like the fields. Each needs an `id`.

The memory backend is for trying things out and for tests. Swap in a real engine with `configure()`; the index and the search stay the same.

To turn query parameters into a search in Flask, FastAPI or any other framework, see [Search APIs](../guides/apis.md#any-framework-searchparams).

## Next

- [Defining an index](../guides/defining-an-index.md)
- [Searching](../guides/searching.md)
- [Search pages](../guides/search-pages.md): forms, views and templates in depth
- [Choosing a backend](choosing-a-backend.md)
