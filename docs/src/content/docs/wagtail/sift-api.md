---
title: Using sift's API with Wagtail
description: Search the indexes made from search_fields with sift's API, build a site search page, and search in the visitor's locale.
---

The indexes that django-sift-modelsearch makes from `search_fields` are ordinary sift indexes. This page covers searching them with sift's API, a site search page with facets, and locales. The setup is covered in [Setup and how it works](setup.md).

## Searching a made index

`index_of(Model)` returns the index for a model. You can search it with sift's API, and scope it with any queryset through `sift.in_queryset()`:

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

## A site search page

A [`SearchView`](../django/search-pages.md) with `index = PageIndex` uses the index's default form, with facets and sorting. Admins can adjust that form in the search console.

```python
import django_sift as sift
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

On a search engine, `in_queryset()` sends the queryset's ids with the search, up to `SEARCH_QUERYSET_LIMIT` (10,000). For larger scopes, filter on a field the index stores instead, such as `PageIndex.live == True`. See [Security](../django/security.md#permissions-in-other-tables).

The demo's `/journal/search/` page works the same way, with a form of its own and a mixin that scopes both the page and its autocomplete. See `demo/journal/views.py`.

## Type checking

The fields of a made index are read when Django starts, so type checkers see them as `Any`. For typed fields, take over the index in code as described in [Taking over indexes](taking-over.md).

## Locales

`django_sift_wagtail` registers Wagtail's locales as a [translation source](../guides/languages.md#one-object-per-language), `WagtailLocales`. It covers every model with `TranslatableMixin`, and its languages are `WAGTAIL_CONTENT_LANGUAGES`, or `LANGUAGES` if that isn't set. Indexes you write yourself over translatable pages and snippets then only find the visitor's language.

The indexes made from `search_fields` don't filter by language, because Wagtail's admin searches every locale. In your own views, filter by locale yourself:

```python
Page.objects.live().filter(locale=Locale.get_active()).search(q)
```

## See also

- [Search pages](../django/search-pages.md)
- [Security in Django](../django/security.md#permissions-in-other-tables)
- [Languages](../guides/languages.md#one-object-per-language)
