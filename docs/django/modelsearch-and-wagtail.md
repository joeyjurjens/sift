# From django-modelsearch and Wagtail to sift

Wagtail's search is django-modelsearch: models declare `search_fields`, code calls `Page.objects.search(q)`, and a backend runs it. That works until a project needs more than modelsearch offers: real facets, value groups, search profiles per kind of search, boosts by popularity or date, curated results, analytics, synonyms someone can edit, an engine other than Elasticsearch or the database. Projects then end up replacing modelsearch's query compiler or working around it.

sift doesn't ask you to start over. It replaces what's underneath in three steps, each useful on its own:

1. **Switch the backend.** Nothing in your code or in Wagtail changes. Everything that searched still searches, now on sift's engines, with what sift's console sets up (synonyms, curations, stopwords, analytics) and the console in Wagtail's admin.
2. **Use sift in your own code.** Start from a queryset as you would (Wagtail scopes pages well) and go on with sift: facets, profiles, forms, views, an API.
3. **Own the index.** Print the index made from `search_fields` as code, and change it as sift allows: variants, value groups, translations, typed field expressions. Wagtail's admin then searches with yours.

Packages: [django-sift-modelsearch](../../packages/django-sift-modelsearch/README.md) does steps 1 to 3 for any modelsearch project; [django-sift-wagtail](../../packages/django-sift-wagtail/README.md) adds what's Wagtail's own (the console in its admin, admin listings for models without `search_fields`).

## 1. Switch the backend

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
    "django_sift_wagtail",  # with Wagtail
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700"},
    }
}
# Wagtail; MODELSEARCH_BACKENDS without it.
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then `manage.py update_index`. Each model gets a sift index made from its `search_fields`, and modelsearch's searches run on it: the admin's page search, choosers, listings, the API, and `.search()` in your code. Filters on the queryset (a section's pages, a locale, `live()`) run in the engine where they mean the same, and in the database otherwise, so results are the same as before. What the backend can't do is what modelsearch's API can't ask for: that's step 2.

## 2. Use sift in your own code

The index made from `search_fields` is a sift index like any other: `index_of(Page)` gives it. Search it with sift's API, and scope it with any queryset Wagtail or Django can express, `sift.in_queryset()` ([querysets in a search](database-backends.md#using-querysets-in-a-search)):

```python
import django_sift as sift
from django_sift_modelsearch.indexes import index_of
from myblog.models import BlogPage
from wagtail.models import Page

PageIndex = index_of(Page)


def blog_search(blog, text):
    return (
        PageIndex.search(text)
        .filter(sift.in_queryset(BlogPage.objects.live().child_of(blog)))
        .facet(PageIndex.featured.terms())
        .page(1, size=20)
        .execute()
    )
```

`results.objects()` gives the pages as their own types (`BlogPage`, with its fields), in the engine's order. The queryset can be anything (`public()`, permissions, joins): the database runs it. On a search engine its objects travel as ids, up to `SEARCH_QUERYSET_LIMIT` (10,000); for scopes larger than that, filter on what the index stores (`PageIndex.live == True`).

A made index's fields are read at runtime (`PageIndex.featured`), so type checkers see them as `Any`: the class is made from `search_fields` when Django starts. For typed fields, own the index (step 3); the code stays the same.

A site's search page, with facets and sorting from sift's generated form (adjustable in the console), scoped by Wagtail:

```python
import django_sift as sift
from django_sift.views import SearchView
from django_sift_modelsearch.indexes import index_of
from wagtail.models import Locale, Page

PageIndex = index_of(Page)


class SiteSearchView(SearchView):
    index = PageIndex
    template_name = "search.html"
    load_objects = True

    def get_base_search(self, form):
        # The index's restrictions first (search_for(request)), then Wagtail's scope.
        live = Page.objects.live().filter(locale=Locale.get_active())
        return super().get_base_search(form).filter(sift.in_queryset(live))
```

The same works with sift's JSON view, DRF view and sift.js; see [forms and views](forms-and-views.md).

## 3. Own the index

The made index is enough to start. When you want more than `search_fields` can say, print it as code and register it in a `sift.py` module of your app:

```bash
python manage.py sift_modelsearch_export wagtailcore.Page > myproject/search/sift.py
```

The printed class builds on `ModelSearchIndex`, which indexes a model and the models inheriting from it as modelsearch does (each page as its own page type, both when indexing and when loading results). From then on it's an ordinary sift index ([indexes](../indexes.md)), typed: `PageIndex.featured` is a `BooleanField` to your editor and type checker, and step 2's code is unchanged. Add variants ("as you type", exact for sorting), value groups, per-language fields, typed filters (`PageIndex.featured == True`), profiles. Wagtail's admin, `Page.objects.search()` and step 2's code all use yours, since a registered index wins over a made one. `search_fields` can stay for Wagtail's own checks, or go.

## What changes, what doesn't

| | Before | After step 1 | After steps 2 and 3 |
|---|---|---|---|
| Wagtail's admin search, choosers, API | modelsearch's backend | sift's engines and rules | the same, on your index |
| `Page.objects.search(q)` | modelsearch | sift, same results | still works |
| Facets | `.facet(field)`: counts of one field | the same | sift's facets: several, value groups, buckets, selections |
| Relevance | boosts in `search_fields` | the same | profiles, popularity and date boosts, curations, synonyms in the console |
| Engines | Elasticsearch, OpenSearch, the database | any of sift's | any of sift's |
