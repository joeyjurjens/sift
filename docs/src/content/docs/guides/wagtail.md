---
title: Wagtail and django-modelsearch
description: Run Wagtail's search and django-modelsearch on sift, use sift's API on the same indexes, and take over an index in code.
---

Wagtail's search is built on django-modelsearch. Models declare `search_fields`, code calls `Page.objects.search(q)`, and a search backend runs the search. `django-sift-modelsearch` is a modelsearch backend that runs on sift. `django-sift-wagtail` adds Wagtail-specific parts on top, such as the search console in Wagtail's admin.

Your models and templates don't change. Wagtail's admin search, choosers, snippet listings, its API and `Page.objects.live().search(q)` all run on sift. You get sift's backends, and the synonyms, curations, stopwords and field boosts you set in the search console. These searches aren't recorded in sift's [analytics](analytics.md). Analytics records the searches made through sift's own views, such as a [`SearchView`](#a-site-search-page).

The Wagtail journal in the demo (`demo/journal/`) is a working example. See `demo/README.md`.

## Why sift instead of modelsearch's own backends

django-modelsearch ships a database backend and backends for Elasticsearch and OpenSearch. The database backend uses PostgreSQL full-text search, MySQL FULLTEXT or SQLite FTS5, and falls back to `icontains` on other databases. These backends are a good default. The database backend needs no extra service, and filters and ordering run exactly in the engine.

sift adds more engines: Meilisearch, Typesense and Solr, as well as Elasticsearch, OpenSearch, PostgreSQL and SQLite. On PostgreSQL, modelsearch maps all field boosts onto four fixed weights. sift passes boosts as numbers where the engine supports it.

Admins can change relevance settings in the search console without a deploy. These include synonyms, stopwords, pinned and hidden results, and field boosts, with a preview before saving. With modelsearch, synonyms and stopwords mean writing analyzer or text search configuration.

sift uses typo tolerance where the engine offers it. With modelsearch you only get it with an explicit `Fuzzy` query on PostgreSQL, Elasticsearch or OpenSearch.

You can also use sift's API on the same indexes. That gives you facets with ranges and multi-select, search forms and views, autocomplete and sift.js, and analytics for the searches made through sift's views. You can also take control of Wagtail's own indexes by registering a sift index for `Page`, `Image` or `Document`.

There are limitations. Queryset filters and orderings that the index can't express run in the database over the first `CANDIDATES` (1,000) matches, where modelsearch raises an error instead. sift's change tracking indexes saves itself, so modelsearch's `search_auto_update` and `AUTO_UPDATE` settings don't apply (see [Indexing changes](#indexing-changes)). And sift is another layer: if the database backend's search is good enough for your site, you don't need sift.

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
| `RelatedFields(name, [...])` | A field `<name>_<sub>` for each sub-field, over the related objects, with the sub-field's boost. A sub-field that is both searched and filtered also gets `<name>_<sub>_filter`, a facetable keyword copy. A `RelatedFields` inside another gives `<name>_<inner>_<sub>`. |

When several entries name the same field, it gets the highest of their boosts.

A `FilterField` on a number, date or yes/no model field becomes the matching sift type. Any other `FilterField` becomes a keyword field.

As in modelsearch, a model and the models that inherit from it share one index. On a Wagtail site, all page types are in one index. Values are read the way modelsearch reads them, from each object's most specific instance.

## How searches run

The query becomes a sift query. modelsearch's `PlainText`, `Phrase`, `Fuzzy`, `Boost`, `And`, `Or`, `Not` and `MatchAll` are supported. `autocomplete(q)` matches the last word as a prefix.

sift weights fields rather than parts of a query. A boost that doesn't change the order of the results is dropped. That covers a `Boost` around the whole query, the same boost on every branch of an `And` or `Or`, and `PlainText(boost=...)` on its own. A boost that weighs one branch against another, such as `Boost(PlainText("a"), 2) | PlainText("b")`, raises `UnsupportedFeature`. Weigh fields instead, with `SearchField(boost=...)` or a field's boost in the search console.

`Fuzzy(operator="and")` requires every word to match, each with its own typo tolerance. `Fuzzy(unaccent=True)` is ignored: whether accents matter depends on the engine and the field's analyzer.

`fields=` names the fields to search, as `search_fields` names them. Each keeps its boost, including a boost changed in the search console. A field the index doesn't search raises modelsearch's `SearchFieldError`.

The queryset's filters become engine filters when the engine can express them exactly. That covers `exact`, `in`, comparisons, `range`, `startswith` and `isnull`, combined with and, or and not. With `order_by_relevance=False`, the queryset's ordering becomes the engine's when every field in it is sortable in the index, such as a `FilterField`. Pages and counts are then exact.

Other filters include joins and `icontains`, and other orderings include fields the index can't sort by. For these, the engine finds the first `CANDIDATES` matches by relevance, and the database then applies the queryset to them. Matches beyond the candidates are left out. `CANDIDATES` is 1,000 by default. On Typesense it's at most 250, its largest page.

The backend takes these options in its `WAGTAILSEARCH_BACKENDS` entry:

| Option | Default | Meaning |
|---|---|---|
| `CANDIDATES` | `1000` | How many hits the engine returns when the database has to finish the filtering |
| `USING` | Each index's first backend | An alias from `SEARCH_BACKENDS` |

### Indexing changes

With sift's change tracking on, which is the default, sift indexes saves and deletes itself. It follows `SEARCH_INDEXING` for every model, so a model's `search_auto_update = False` and a backend's `AUTO_UPDATE: False` don't stop it. The system checks warn about both (`sift_modelsearch.W002` and `W003`).

With `SEARCH_INDEXING = {"mode": "off"}`, the backend indexes on modelsearch's signals instead, and both settings apply as they do in modelsearch.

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

This works for Wagtail's own models too. For example, to take over the image index:

```bash
python manage.py sift_modelsearch_export wagtailimages.Image > media/sift.py
```

From then on it's an ordinary, typed sift index. You can add variants, value groups, translated fields and search profiles. A registered index always takes precedence over a made one, so Wagtail's admin, `Page.objects.search()` and your own code all use it. You can keep `search_fields` on the models for Wagtail's own checks.

If a model has more than one registered index, an index built on `ModelSearchIndex` takes precedence over a plain `ModelIndex`. Two candidates of the same kind are a system check error (`sift_modelsearch.E001`). A plain `ModelIndex` serving a model that modelsearch indexes is a warning (`sift_modelsearch.W001`), because it loads each object as the model it was saved through and can't tell subclasses apart.

## The console in Wagtail's admin

With `django_sift_wagtail` installed, the [search console](search-console.md) appears in Wagtail's menu as **Search console**. It lives at `sift/` under Wagtail's admin URL, which is `/admin/sift/` with Wagtail's default URL configuration. It uses Wagtail's header, breadcrumbs, theme and login. The permissions are the same as in the Django admin. Links to the Django admin's lists of index jobs and pending changes are left out, because Wagtail editors may not have access to the Django admin.

The search pages generated for these indexes leave out ids, relations and Wagtail's bookkeeping fields, such as `path`, `depth`, `locked`, `show_in_menus` and `translation_key`. The console's result cards leave them out too, and show them in the full document. Searches can still filter on those fields.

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
