---
title: Taking over indexes and admin listings
description: Take over a made index as typed code, search Wagtail listings and choosers with sift, and hide bookkeeping fields from generated forms.
---

When `search_fields` can't express what you need, you can take over an index in code. This page covers that, admin listings and choosers for models without `search_fields`, and hiding fields from generated search pages.

## Taking over an index in code

Print the made index as code:

```bash
python manage.py sift_modelsearch_export wagtailcore.Page > blog/sift.py
```

Put the output in a `sift.py` module of one of your apps, so django-sift finds it at startup. The printed class is registered with `@sift.register` and builds on `ModelSearchIndex`, which indexes a model and its subclasses the way modelsearch does.

This works for Wagtail's own models too. For example, to take over the image index:

```bash
python manage.py sift_modelsearch_export wagtailimages.Image > media/sift.py
```

From then on it's an ordinary, typed sift index. You can add variants, value groups, translated fields and search profiles. A registered index always takes precedence over a made one, so Wagtail's admin, `Page.objects.search()` and your own code all use it. You can keep `search_fields` on the models for Wagtail's own checks.

If a model has more than one registered index, an index built on `ModelSearchIndex` takes precedence over a plain `ModelIndex`. Two candidates of the same kind are a system check error (`sift_modelsearch.E001`). A plain `ModelIndex` serving a model that modelsearch indexes is a warning (`sift_modelsearch.W001`), because it loads each object as the model it was saved through and can't tell subclasses apart.

## Listings and choosers without `search_fields`

Wagtail only uses a search backend for models with `search_fields`. Other listings filter with `icontains` in the database, and their snippet choosers have no search box. If a model has a sift index of its own, register it with django-sift-wagtail's viewsets instead of Wagtail's:

```python
from wagtail import hooks
from wagtail.snippets.models import register_snippet

from django_sift_wagtail.viewsets import ModelViewSet, SnippetViewSet


class AuthorViewSet(SnippetViewSet):
    model = Author


class CategoryViewSet(ModelViewSet):
    model = Category
    form_fields = ["name", "description"]


register_snippet(AuthorViewSet)


@hooks.register("register_admin_viewset")
def register_category_viewset():
    return CategoryViewSet("categories")
```

They work like Wagtail's `SnippetViewSet` and `ModelViewSet`. The listing searches the model's sift index, and so does the snippet's chooser. If the index has fields with `autocomplete=True`, they match as you type. Otherwise they match whole words.

A viewset's `search_fields` limits the listing's search to those index fields. `search_backend_name` picks the backend from `WAGTAILSEARCH_BACKENDS` when it's sift's. Set it to `None` to search the listing in the database, as Wagtail does.

The views are in `django_sift_wagtail.views`: `SnippetIndexView` and `ModelIndexView` for listings, `ChooseView` and `ChooseResultsView` for snippet choosers. To add sift's search to a listing view of your own, put `SearchMixin` before Wagtail's view class:

```python
from wagtail.admin.views.generic.models import IndexView

from django_sift_wagtail.views import SearchMixin


class ReportIndexView(SearchMixin, IndexView):
    pass
```

The demo's author snippets and categories use the viewsets (`demo/journal/wagtail_hooks.py`).

## Hiding bookkeeping fields

A package that builds on modelsearch can keep its bookkeeping fields out of generated search pages with `hide_from_forms()`. Searches can still filter on the hidden fields:

```python
from django_sift_modelsearch.indexes import hide_from_forms

hide_from_forms("path", "depth", "translation_key")
```

This is how django-sift-wagtail hides Wagtail's page tree fields.

## See also

- [Setup and how it works](setup.md)
- [Model indexes](../django/model-indexes.md)
- [Management commands](../reference/django/management-commands.md#commands-of-the-other-packages)
