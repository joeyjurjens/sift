---
title: Wagtail and django-modelsearch
description: Run Wagtail's search and django-modelsearch on sift, then use sift's API and own the index.
---

Wagtail's search is django-modelsearch: models declare `search_fields`, code calls `Page.objects.search(q)`, and a backend runs it. `django-sift-modelsearch` is such a backend, running on sift. Nothing in your code or in Wagtail changes, and you get sift's engines, console, synonyms, curations and analytics.

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
    "django_sift_wagtail",  # with Wagtail
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700"},
    }
}

WAGTAILSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
# Without Wagtail: MODELSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then build the indexes:

```bash
python manage.py update_index   # Wagtail; rebuild_modelsearch_index without it
```

Wagtail's admin search, choosers, snippet listings, its API and `Page.objects.live().search(q)` now run on sift. This works for Wagtail 7.4 LTS and later.

## How it maps

Each model gets a sift index made from its `search_fields`:

| `search_fields` | sift |
|---|---|
| `SearchField(name, boost=)` | A searchable `TextField` with that boost |
| `AutocompleteField(name)` | The same field, found as you type |
| `FilterField(name)` | A field filtered and sorted on, typed after the model field. Named `<name>_filter` when it's also searched. |
| `RelatedFields(name, [...])` | `<name>_<sub>`, over the related objects; a sub-field both searched and filtered also gets `<name>_<sub>_filter`, a facetable keyword copy |

A model and the models inheriting from it share one index, as in modelsearch: a Wagtail site's page types are one index. Values are read as modelsearch reads them, from each object's most specific instance.

How a modelsearch search runs:

- **The query** (`PlainText`, `Phrase`, `Fuzzy`, `And`, `Or`, `Not`, `MatchAll`) becomes a sift query. `Boost` raises `UnsupportedFeature`: sift weighs fields, not parts of a query.
- **Queryset filters** the engine can express exactly (`exact`, `in`, comparisons, `range`, `startswith`, `isnull`, with and, or, not) become engine filters. Pages and counts are then exact.
- **Anything else** (a join, `icontains`, ordering by the queryset's own fields): the engine finds the first `CANDIDATES` (1,000; 250 on Typesense, its largest page) by relevance, and the database applies the queryset to them. Matches past the candidates are left out.

Backend options, in the `WAGTAILSEARCH_BACKENDS` entry:

| Option | Default | Meaning |
|---|---|---|
| `CANDIDATES` | `1000` | Hits the engine returns when the database must finish the filtering |
| `USING` | each index's first | One of `SEARCH_BACKENDS` |

With sift's change tracking on (the default), sift indexes saves itself. With `SEARCH_INDEXING = {"mode": "off"}`, the backend indexes on modelsearch's signals.

## Use sift's API on these indexes

The made indexes are sift indexes. `index_of(Model)` returns one. Search it with sift's API, and scope it with any queryset, using `sift.in_queryset()`:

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

`results.objects()` returns each page as its own type (`BlogPage`), in the engine's order.

A site search page, with facets and sorting from the index's default form (adjustable in the console):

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

On a search engine, `in_queryset()` sends the queryset's ids with the search, up to `SEARCH_QUERYSET_LIMIT` (10,000). For larger scopes, filter on a field the index stores, such as `PageIndex.live == True`. See [Security](security.md#permissions-in-other-tables).

A made index's fields are read when Django starts, so type checkers see them as `Any`. For typed fields, own the index.

## Own the index

When `search_fields` can't say what you need, print the made index as code:

```bash
python manage.py sift_modelsearch_export wagtailcore.Page > myproject/search/sift.py
```

The printed class builds on `ModelSearchIndex`, which indexes a model and its subclasses as modelsearch does. From then on it's an ordinary, typed sift index: add variants, value groups, translated fields, profiles. A registered index always wins over a made one, so Wagtail's admin, `Page.objects.search()` and your code all use yours. `search_fields` can stay for Wagtail's own checks.

## What django-sift-wagtail adds

### The console in Wagtail's admin

The [search console](search-console.md) appears in Wagtail's menu as **Search console**, at `/admin/sift/`, in Wagtail's theme and behind Wagtail's login. Permissions are the same as in Django's admin. The search pages made for these indexes leave out ids, relations and Wagtail's bookkeeping (`path`, `depth`, `translation_key`), which searches still filter on.

### Listings without `search_fields`

Wagtail only uses a search backend for models with `search_fields`. Other listings filter with `icontains` in the database. For a model with a sift index of its own, give its listing sift's view:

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

The listing matches as you type when the index has `autocomplete=True` fields, and by whole words otherwise.

### Locales

`django_sift_wagtail` adds Wagtail's locales as a [translation source](languages.md#one-object-per-language-wagtail). Indexes of your own over translatable pages and snippets then find only the visitor's language.

The indexes made from `search_fields` don't filter by language themselves, because Wagtail's admin searches every locale. Filter by locale in your own views: `Page.objects.live().filter(locale=Locale.get_active()).search(q)`.

### For integrations

A package building on modelsearch can keep its bookkeeping fields out of generated search pages, while searches still filter on them:

```python
from django_sift_modelsearch.indexes import hide_from_forms

hide_from_forms("path", "depth", "translation_key")
```

## Next

- [Search pages](search-pages.md)
- [Search console](search-console.md)
- [Languages](languages.md)
