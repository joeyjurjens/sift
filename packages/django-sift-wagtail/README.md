# django-sift-wagtail

Wagtail on [sift](../../README.md). Wagtail's search is django-modelsearch, so [django-sift-modelsearch](../django-sift-modelsearch/README.md) is what runs it: the admin's page search, choosers, snippet listings, the API and `Page.objects.live().search(q)` on sift's engines, with indexes made from `search_fields`. This package adds what's Wagtail's own: sift's console in Wagtail's admin, snippets searched without `search_fields`, and Wagtail's page bookkeeping kept out of search pages.

For Wagtail 7.4 LTS and later.

## Set up

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
    "django_sift_wagtail",
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {...},
    }
}
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then `manage.py update_index`. How searches run, the made indexes and their options: [django-sift-modelsearch](../django-sift-modelsearch/README.md).

## Snippets without search_fields

Wagtail only searches `Indexed` models with a backend. A snippet with a sift index of its own needs no `search_fields` and no `Indexed`:

```python
from django_sift_wagtail.views import SiftIndexView


class ProductViewSet(SnippetViewSet):
    model = Product
    index_view_class = SiftIndexView
```

## Languages

Wagtail keeps a page per locale; the indexes here don't filter by language themselves, because Wagtail's admin searches every locale and filters through the queryset. Filter by locale in your own views (`Page.objects.live().filter(locale=Locale.get_active()).search(q)`), which becomes an engine filter.

## The console in Wagtail's admin

sift's console (indexes, fields, search pages, relevance, merchandising, insights, analyzers) is in Wagtail's menu as **Search console**, at `/admin/sift/`, in Wagtail's frame and theme, behind Wagtail's login. Who sees what follows the same permissions as in Django's admin (`django_sift.view_indexjob` to look, and each section's own to change things). The indexes made from `search_fields` show there like any other; their generated search page leaves out ids, relations and Wagtail's page tree and translation bookkeeping (`path`, `depth`, `translation_key`, …), which searches still filter on.
