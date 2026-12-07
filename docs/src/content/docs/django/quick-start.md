---
title: Quick start (Django)
description: Index a Django model, keep the index up to date and add a search page.
---


This page builds a search page for news articles in a Django project. It indexes a model, keeps the index up to date, and adds a search page with facets.

You need `django-sift` installed, `"django_sift"` in `INSTALLED_APPS` and `SEARCH_BACKENDS` set, as described in [Installation](../start/installation.mdx#configure-a-backend). The examples assume a `blog` app with an `Article` model.

## Define an index

Create a `sift.py` module in your app. django-sift imports it at startup, the way the admin imports `admin.py`.

```python title="blog/sift.py"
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

The fields are the same as in the [plain Python quick start](../start/quick-start.md). Each field reads the model attribute with the same name. `get_queryset()` decides which articles are in the index. `@sift.register` lets django-sift find the index, so it can keep it up to date and show it in the admin.

## Index the articles

```bash
python manage.py sift rebuild
```

After this, saving or deleting an `Article` updates the index automatically.

## Search

The search API is the same as in plain Python. See [Searching](../guides/searching.md). A model index also loads the model instances for the hits:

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

## Add a search page

`searchform_factory()` generates a search form from the index. `SearchView` runs the search and renders a template:

```python title="blog/views.py"
from django_sift.forms import searchform_factory
from django_sift.views import SearchView

from .sift import ArticleIndex


class ArticleSearchView(SearchView):
    form_class = searchform_factory(ArticleIndex)
    template_name = "blog/search.html"
```

```python title="blog/urls.py"
from django.urls import path

from .views import ArticleSearchView

urlpatterns = [path("search/", ArticleSearchView.as_view(), name="search")]
```

The generated form has a text box named `q`. It also has a checkbox list for each facetable field, a minimum and maximum for each filterable number or date field, and a choice of sort order.

The template receives the form, the results, the hits and Django's pagination objects:

```jinja title="blog/templates/blog/search.html"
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

## Next steps

- [Model indexes](model-indexes.md) covers choosing objects, related models and registering indexes.
- [Automatic updates](automatic-updates.md) covers when changes are written, task mode and background workers.
- [Search pages](search-pages.md) covers forms, views and templates in depth.
- [Search console](search-console.md) covers what admins can change without a deploy.
