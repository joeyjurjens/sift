# django-sift-wagtail

Wagtail on [sift](https://github.com/joeyjurjens/sift). Wagtail's search is django-modelsearch, so [django-sift-modelsearch](https://pypi.org/project/django-sift-modelsearch/) is what runs it: the admin's page search, choosers, snippet listings, the API and `Page.objects.live().search(q)` on sift's engines, with indexes made from `search_fields`. This package adds what's Wagtail's own: sift's console in Wagtail's admin, snippets searched without `search_fields`, Wagtail's page bookkeeping kept out of search pages, and Wagtail's locales as a translation source, so indexes of translatable pages and snippets find each visitor's language ([languages](https://joeyjurjens.github.io/sift/guides/languages/#one-object-per-language-wagtail)).

**The gain is sift itself, not compatibility.** Switching changes nothing for Wagtail or your code; then go on with sift's full API from any queryset (scoped by any queryset with `sift.in_queryset()`: facets, profiles, forms, views), and own the index when `search_fields` isn't enough. The steps: [Wagtail and django-modelsearch](https://joeyjurjens.github.io/sift/guides/wagtail/).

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
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {...},
    }
}
WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then `manage.py update_index`. How searches run, the made indexes and their options: [django-sift-modelsearch](https://pypi.org/project/django-sift-modelsearch/).

## Admin listings without search_fields

Models that inherit modelsearch's `Indexed` already search with sift everywhere in Wagtail's admin, snippets and `ModelViewSet`s alike, through `WAGTAILSEARCH_BACKENDS`. Wagtail only uses a search backend for those; other models' listings filter with `icontains` in the database. A model with a sift index of its own needs no `search_fields` and no `Indexed`; give its listing sift's view:

```python
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.snippets.views.snippets import SnippetViewSet

from django_sift_wagtail.views import ModelIndexView, SnippetIndexView


class ProductViewSet(SnippetViewSet):
    model = Product
    index_view_class = SnippetIndexView


class SupplierViewSet(ModelViewSet):
    model = Supplier
    index_view_class = ModelIndexView
```

The search matches as you type when the index has `autocomplete=True` fields, by whole words otherwise.

## Languages

Wagtail keeps a page per locale; the indexes here don't filter by language themselves, because Wagtail's admin searches every locale and filters through the queryset. Filter by locale in your own views (`Page.objects.live().filter(locale=Locale.get_active()).search(q)`), which becomes an engine filter.

## The console in Wagtail's admin

sift's console (indexes, fields, search pages, relevance, merchandising, insights, analyzers) is in Wagtail's menu as **Search console**, at `/admin/sift/`, in Wagtail's frame and theme, behind Wagtail's login. Who sees what follows the same permissions as in Django's admin (`django_sift.view_indexjob` to look, and each section's own to change things). The indexes made from `search_fields` show there like any other; their generated search page leaves out ids, relations and Wagtail's page tree and translation bookkeeping (`path`, `depth`, `translation_key`, …), which searches still filter on.
