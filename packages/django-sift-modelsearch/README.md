# django-sift-modelsearch

[django-modelsearch](https://github.com/kaedroho/django-modelsearch) on [sift](https://github.com/joeyjurjens/sift): `Model.objects.search(q)` and `autocomplete(q)` run on sift's engines (Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, Postgres, SQLite), with what sift's console sets up: synonyms, curations, stopwords, search profiles, analytics. Wagtail's search is modelsearch (since 7.2), so this is also what Wagtail runs on; [django-sift-wagtail](https://pypi.org/project/django-sift-wagtail/) adds what's Wagtail's own.

**The gain is sift itself, not compatibility.** Switching changes nothing for Wagtail or your code; then go on with sift's full API from any queryset (scoped by any queryset with `sift.in_queryset()`: facets, profiles, forms, views), and own the index when `search_fields` isn't enough. The steps: [Wagtail and django-modelsearch](https://joeyjurjens.github.io/sift/guides/wagtail/).

## Set up

```python
INSTALLED_APPS = [
    # ...
    "modelsearch",
    "django_sift",
    "django_sift_modelsearch",  # after django_sift
]

SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {...},
    }
}
MODELSEARCH_BACKENDS = {"default": {"BACKEND": "django_sift_modelsearch.backend"}}
```

Then `manage.py rebuild_modelsearch_index` (or sift's `manage.py sift rebuild`).

## Nothing to rewrite

Each model modelsearch searches gets a sift index made from its `search_fields`:

| `search_fields` | sift |
|---|---|
| `SearchField(name, boost=)` | searchable `TextField` with that boost |
| `AutocompleteField(name)` | the same field, found as you type |
| `FilterField(name)` | a field filtered and sorted on, typed after the model field (`<name>_filter` when it's also searched) |
| `RelatedFields(name, [...])` | `<name>_<sub>`, over the related objects; a sub-field both searched and filtered also gets `<name>_<sub>_filter`, a facetable keyword copy |

A model and the indexed models inheriting from it share one index, as in modelsearch (a Wagtail site's page types are one index): a search of a subclass finds only its own. Values are read as modelsearch reads them (`get_searchable_content()`, tags), from each object's most specific instance. The console shows these indexes like any other, so fields can be added, variants made and relevance tuned there.

To own an index instead, print it as code and register it in a `sift.py` module: a sift index registered for a model always wins.

```bash
python manage.py sift_modelsearch_export shop.Product
```

## How searches run

- The query (text, or modelsearch's `PlainText`, `Phrase`, `Fuzzy`, `And`, `Or`, `Not`, `MatchAll`) becomes sift's. `Boost` raises `UnsupportedFeature`: sift weighs fields (`SearchField(boost=)`), not parts of a query; `fields=` names fields as `search_fields` does; `autocomplete()` matches the last word as a prefix.
- The queryset's filters (in Wagtail: a section's pages, a locale, live, a user's own) become filters the engine applies, where they mean exactly the same: `exact`, `in`, comparisons, `range`, `startswith` (the page tree), `isnull`, with and, or and not. Pages and counts are then the engine's, exact.
- Anything else (a join, a subquery, `icontains`, ordering by the queryset's own fields): the engine finds the candidates, the first `CANDIDATES` (1000; 250 on Typesense, its largest page) by relevance, and the database applies the queryset to them. Every filter is honoured and the queryset's ordering kept; matches past the candidates are left out.

Options in the backend's entry: `CANDIDATES`, and `USING` (one of `SEARCH_BACKENDS`; default each index's first).

## Indexing

With sift's change tracking on (`SEARCH_INDEXING`, the default), sift indexes saves itself; the backend leaves them to it. With it off, the backend indexes on modelsearch's signals. `rebuild_modelsearch_index` (Wagtail: `update_index`) rebuilds through sift, swapping the new documents in at once where the engine can.

## Going on with sift

The made indexes are sift indexes like any other: search them with sift's API, scoped by any queryset.

```python
import django_sift as sift
from django_sift_modelsearch.indexes import index_of

ProductIndex = index_of(Product)
results = (
    ProductIndex.search("kettle")
    .filter(sift.in_queryset(Product.objects.filter(brand__name="Acme")))
    .facet(ProductIndex.available.terms())
    .execute()
)
results.objects()  # the products, each as its own type, in the engine's order
```

`sift.in_queryset()` takes any queryset: the database runs it (see [querysets in a search](https://joeyjurjens.github.io/sift/guides/security/#permissions-in-other-tables)). A made index's fields are read at runtime (typed `Any`); for typed ones, own the index: `sift_modelsearch_export` prints it as code on `ModelSearchIndex`, and the code above stays the same.

## For integrations

A package building on modelsearch (Wagtail) can keep its bookkeeping fields out of the search pages made for these indexes, while searches still filter on them:

```python
from django_sift_modelsearch.indexes import hide_from_forms

hide_from_forms("path", "depth", "translation_key")
```
