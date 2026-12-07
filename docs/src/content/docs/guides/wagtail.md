---
title: Wagtail and django-modelsearch
description: Run Wagtail's search and django-modelsearch on sift, use sift's API on the same indexes, and take over an index in code.
---

Wagtail's search is built on django-modelsearch. Models declare `search_fields`, code calls `Page.objects.search(q)`, and a search backend runs the search. `django-sift-modelsearch` is a modelsearch backend that runs on sift. `django-sift-wagtail` adds Wagtail-specific parts on top, such as the search console in Wagtail's admin.

Your models and templates don't change. Wagtail's admin search, choosers, snippet listings, its API and `Page.objects.live().search(q)` all run on sift. You get sift's backends, and the search console's synonyms, curations and analytics.

The Wagtail journal in the demo (`demo/journal/`) is a working example. See `demo/README.md`.

## Installation

django-sift-wagtail requires Wagtail 7.4 or later. Install it:

```bash
pip install django-sift-wagtail
```

For a Django project that uses django-modelsearch without Wagtail, install `django-sift-modelsearch` instead.

Add the apps to `INSTALLED_APPS`. `django_sift_modelsearch` must come after `django_sift`:

```python
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",
    "django_sift_wagtail",  # only with Wagtail
]
```

Configure a sift backend in `SEARCH_BACKENDS`, and point Wagtail's search at `django_sift_modelsearch.backend`:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700"},
    }
}

WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Without Wagtail, the setting is `MODELSEARCH_BACKENDS` instead of `WAGTAILSEARCH_BACKENDS`.

Run the migrations, then build the indexes:

```bash
python manage.py migrate
python manage.py update_index
```

Without Wagtail, the command is `rebuild_modelsearch_index`.

## How `search_fields` become an index

django-sift-modelsearch makes a sift index for each model from its `search_fields`:

| `search_fields` entry | sift field |
|---|---|
| `SearchField(name, boost=)` | A searchable `TextField` with that boost |
| `AutocompleteField(name)` | The same text field, also matched as you type |
| `FilterField(name)` | A field to filter and sort on, typed after the model field. If the field is also searched, the filter field is named `<name>_filter`. |
| `RelatedFields(name, [...])` | A field `<name>_<sub>` for each sub-field, over the related objects. A sub-field that is both searched and filtered also gets `<name>_<sub>_filter`, a facetable keyword copy. |

A `FilterField` on a number, date or yes/no model field becomes the matching sift type. Any other `FilterField` becomes a keyword field.

As in modelsearch, a model and the models that inherit from it share one index. On a Wagtail site, all page types are in one index. Values are read the way modelsearch reads them, from each object's most specific instance.

## How searches run

The query becomes a sift query. modelsearch's `PlainText`, `Phrase`, `Fuzzy`, `And`, `Or`, `Not` and `MatchAll` are supported. `Boost` raises `UnsupportedFeature`, because sift weights fields rather than parts of a query. `autocomplete(q)` matches the last word as a prefix.

The queryset's filters become engine filters when the engine can express them exactly. That covers `exact`, `in`, comparisons, `range`, `startswith` and `isnull`, combined with and, or and not. Pages and counts are then exact.

Other filters include joins, `icontains`, and ordering by the queryset's own fields. For these, the engine finds the first `CANDIDATES` matches by relevance, and the database then applies the queryset to them. Matches beyond the candidates are left out. `CANDIDATES` is 1,000 by default. On Typesense it's at most 250, its largest page.

The backend takes these options in its `WAGTAILSEARCH_BACKENDS` entry:

| Option | Default | Meaning |
|---|---|---|
| `CANDIDATES` | `1000` | How many hits the engine returns when the database has to finish the filtering |
| `USING` | Each index's first backend | An alias from `SEARCH_BACKENDS` |

With sift's change tracking on, which is the default, sift indexes saves and deletes itself. With `SEARCH_INDEXING = {"mode": "off"}`, the backend indexes on modelsearch's signals instead.

## Using sift's API on these indexes

The indexes made from `search_fields` are ordinary sift indexes. `index_of(Model)` returns the index for a model. You can search it with sift's API, and scope it with any queryset through `sift.in_queryset()`:

```python
import django_sift as sift
from django_sift_modelsearch.indexes import index_of
from wagtail.models import Page

from myblog.models import BlogPage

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

`results.objects()` returns each page as its own type, such as `BlogPage`, in the engine's order.

### A site search page

A [`SearchView`](search-pages.md) with `index = PageIndex` uses the index's default form, with facets and sorting. Admins can adjust that form in the search console.

```python
from django_sift.views import SearchView
from wagtail.models import Locale, Page


class SiteSearchView(SearchView):
    index = PageIndex
    template_name = "search.html"
    load_objects = True

    def get_base_search(self):
        live = Page.objects.live().filter(locale=Locale.get_active())
        return super().get_base_search().filter(sift.in_queryset(live))
```

On a search engine, `in_queryset()` sends the queryset's ids with the search, up to `SEARCH_QUERYSET_LIMIT` (10,000). For larger scopes, filter on a field the index stores instead, such as `PageIndex.live == True`. See [Security](security.md#permissions-in-other-tables).

The demo's `/journal/search/` page works the same way, with a form of its own and a mixin that scopes both the page and its autocomplete. See `demo/journal/views.py`.

### Type checking

The fields of a made index are read when Django starts, so type checkers see them as `Any`. For typed fields, take over the index in code as described below.

## Taking over an index in code

When `search_fields` can't express what you need, print the made index as code:

```bash
python manage.py sift_modelsearch_export wagtailcore.Page > blog/sift.py
```

Put the output in a `sift.py` module of one of your apps, so django-sift finds it at startup. The printed class is registered with `@sift.register` and builds on `ModelSearchIndex`, which indexes a model and its subclasses the way modelsearch does.

From then on it's an ordinary, typed sift index. You can add variants, value groups, translated fields and search profiles. A registered index always takes precedence over a made one, so Wagtail's admin, `Page.objects.search()` and your own code all use it. You can keep `search_fields` on the models for Wagtail's own checks.

## The console in Wagtail's admin

With `django_sift_wagtail` installed, the [search console](search-console.md) appears in Wagtail's menu as **Search console**. It lives at `sift/` under Wagtail's admin URL, which is `/admin/sift/` with Wagtail's default URL configuration. It uses Wagtail's header, breadcrumbs, theme and login. The permissions are the same as in the Django admin. Links to the Django admin's lists of index jobs and pending changes are left out, because Wagtail editors may not have access to the Django admin.

The search pages generated for these indexes leave out ids, relations and Wagtail's bookkeeping fields, such as `path`, `depth`, `locked`, `show_in_menus` and `translation_key`. The console's result cards leave them out too, and show them in the full document. Searches can still filter on those fields.

## Listings without `search_fields`

Wagtail only uses a search backend for models with `search_fields`. Other listings filter with `icontains` in the database. If a model has a sift index of its own, give its listing one of django-sift-wagtail's index views:

```python
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.snippets.views.snippets import SnippetViewSet

from django_sift_wagtail.views import ModelIndexView, SnippetIndexView


class AuthorViewSet(SnippetViewSet):
    model = Author
    index_view_class = SnippetIndexView


class CategoryViewSet(ModelViewSet):
    model = Category
    index_view_class = ModelIndexView
```

The listing then searches the model's sift index. If the index has fields with `autocomplete=True`, it matches as you type. Otherwise it matches whole words.

The demo's author snippets and categories use these views (`demo/journal/wagtail_hooks.py`).

## Locales

`django_sift_wagtail` registers Wagtail's locales as a [translation source](languages.md#one-object-per-language-wagtail). Indexes you write yourself over translatable pages and snippets then only find the visitor's language.

The indexes made from `search_fields` don't filter by language, because Wagtail's admin searches every locale. In your own views, filter by locale yourself:

```python
Page.objects.live().filter(locale=Locale.get_active()).search(q)
```

## Integrations

A package that builds on modelsearch can keep its bookkeeping fields out of generated search pages with `hide_from_forms()`. Searches can still filter on the hidden fields:

```python
from django_sift_modelsearch.indexes import hide_from_forms

hide_from_forms("path", "depth", "translation_key")
```

This is how django-sift-wagtail hides Wagtail's page tree fields.

## See also

- [Search pages](search-pages.md)
- [Search console](search-console.md)
- [Languages](languages.md)
