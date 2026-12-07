---
title: Setup and how it works
description: Run Wagtail's search and django-modelsearch on sift, and how search_fields become sift indexes.
---

Wagtail's search is built on django-modelsearch. Models declare `search_fields`, code calls `Page.objects.search(q)`, and a search backend runs the search. `django-sift-modelsearch` is a modelsearch backend that runs on sift. `django-sift-wagtail` adds Wagtail-specific parts on top, such as the search console in Wagtail's admin.

Your models and templates don't change. Wagtail's admin search, choosers, snippet listings, its API and `Page.objects.live().search(q)` all run on sift. You get sift's backends, and the synonyms, curations, stopwords and field boosts you set in the search console. These searches aren't recorded in sift's [analytics](../django/analytics.md). Analytics records the searches made through sift's own views, such as a [`SearchView`](sift-api.md#a-site-search-page).

The Wagtail journal in the demo (`demo/journal/`) is a working example. See `demo/README.md`.

## Why sift instead of modelsearch's own backends

django-modelsearch ships a database backend and backends for Elasticsearch and OpenSearch. The database backend uses PostgreSQL full-text search, MySQL FULLTEXT or SQLite FTS5, and falls back to `icontains` on other databases. These backends are a good default. The database backend needs no extra service, and filters and ordering run exactly in the engine.

sift adds more engines: Meilisearch, Typesense and Solr, as well as Elasticsearch, OpenSearch, PostgreSQL and SQLite. On PostgreSQL, modelsearch maps all field boosts onto four fixed weights. sift passes boosts as numbers where the engine supports it.

Admins can change relevance settings in the search console without a deploy. These include synonyms, stopwords, pinned and hidden results, and field boosts, with a preview before saving. With modelsearch, synonyms and stopwords mean writing analyzer or text search configuration.

sift uses typo tolerance where the engine offers it. With modelsearch you only get it with an explicit `Fuzzy` query on PostgreSQL, Elasticsearch or OpenSearch.

You can also use sift's API on the same indexes. That gives you facets with ranges and multi-select, search forms and views, autocomplete and sift.js, and analytics for the searches made through sift's views. You can also take control of Wagtail's own indexes by registering a sift index for `Page`, `Image` or `Document`. See [Using sift's API with Wagtail](sift-api.md) and [Taking over indexes](taking-over.md).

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

## The console in Wagtail's admin

With `django_sift_wagtail` installed, the [search console](../django/search-console.md) appears in Wagtail's menu as **Search console**. It lives at `sift/` under Wagtail's admin URL, which is `/admin/sift/` with Wagtail's default URL configuration. It uses Wagtail's header, breadcrumbs, theme and login. The permissions are the same as in the Django admin. Links to the Django admin's lists of index jobs and pending changes are left out, because Wagtail editors may not have access to the Django admin.

The search pages generated for these indexes leave out ids, relations and Wagtail's bookkeeping fields, such as `path`, `depth`, `locked`, `show_in_menus` and `translation_key`. The console's result cards leave them out too, and show them in the full document. Searches can still filter on those fields.

## See also

- [Using sift's API with Wagtail](sift-api.md)
- [Taking over indexes and admin listings](taking-over.md)
- [Search console](../django/search-console.md)
