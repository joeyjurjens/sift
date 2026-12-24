---
title: Object and nested fields
description: Index structured values such as an author or a product's variants, filter within one element, and search date periods.
---

This page covers fields that hold structured values. Use `ObjectField` for a single structured value, such as an article's author. Use `NestedField` for a list of them, such as a product's variants or the periods when a rental is free.

The structure is declared as a subclass of `sift.Object`:

```python
import python_sift as sift


class Author(sift.Object):
    name = sift.KeywordField(filterable=True, sortable=True)
    country = sift.KeywordField(filterable=True, facetable=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True, sortable=True, facetable=True)


class ProductIndex(sift.Index):
    title = sift.TextField()
    designer = sift.ObjectField(Author, null=True)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "products"


ProductIndex.search("shirt").filter(ProductIndex.variants.color == "red")
ProductIndex.search().filter(ProductIndex.designer.country == "it")
```

The sub-fields are fields of the index, named by their path. `ProductIndex.designer.country` is the field `designer.country`. You can search, filter, facet and sort on sub-fields like on any other field, on every backend.

Sub-fields keep their types. A type checker accepts `ProductIndex.variants.stock > 0` and rejects the misspelled `ProductIndex.designer.nmae`.

## Values and documents

An object field reads its value like any other field: from the attribute with the field's name, such as `obj.designer`, or from `source=`. Each sub-field then reads from that object, by its own name or its own `source`.

A callable at the end of a path is called. That means `NestedField(Variant, source="variants.all")` reads a related manager, such as Django's. Instead of a source, a `prepare_<field>()` method can return the value, as a dict or any object.

An empty object needs `ObjectField(..., null=True)`. An empty nested value becomes `[]`.

On hits, `hit.doc.designer` is an `Author` or `None`, and `hit.doc.variants` is a list of `Variant`. Both have typed attributes. In JSON they are nested, as in `{"designer": {"name": ...}, "variants": [{...}]}`.

There are two limits. Objects hold plain fields, not other objects. Sub-fields can't have their own `prepare_<field>()` method, so prepare the whole object instead.

In Django, add the related models to `Meta.related` so that changes to them re-index the document, and prefetch them in `get_queryset()`. See [Related models](../django/model-indexes.md#related-models).

## Filters across elements

A filter on a nested sub-field matches when any element matches, just like a filter on a `ListField`. `ProductIndex.variants.color == "red"` finds products that have a red variant. The facet on `variants.color` counts products per colour.

Two separate filters can be met by different elements. This filter also finds a product with a small red variant and a medium blue one:

```python
.filter(ProductIndex.variants.color == "red", ProductIndex.variants.size == "M")
```

## Filters within one element: `match()`

To require a single variant that is both red and medium, use `match()`:

```python
variants = ProductIndex.variants

results = (
    ProductIndex.search("shirt")
    .filter(variants.match((variants.color == "red") & (variants.size == "M")))
    .execute()
)

for hit in results:
    hit.matched["variants"]  # the Variant objects that matched
```

`match()` takes filters on that field's own sub-fields. You can combine them with `&`, `|` and `~`.

`hit.matched["variants"]` lists the elements that matched, so a result can show the image and price of the red M variant. `hit.matched_positions["variants"]` holds their positions in the list.

A `match()` only fills `hit.matched` when every hit must meet it. That is the case at the top level of the filters or inside `&`. It is not the case under `|` or `~`.

Support for `match()` differs per backend:

| Backend | `match()` |
|---|---|
| Elasticsearch, OpenSearch | Native `nested` query |
| Solr | Native block join |
| PostgreSQL, SQLite | `EXISTS` over the JSON array |
| Typesense | Native, except negation inside `match()` and excluding a `match()` |
| Meilisearch | sift stores each element's filterable values by position and asks Meilisearch to check the conditions at the same position. [One extra request](../reference/backends/meilisearch.md) per search. |
| Memory | Supported |

Turning a field into a `NestedField` on an existing Elasticsearch index requires a rebuild. So does adding the first `NestedField` to a Typesense collection. On Meilisearch, rebuild existing indexes to store the positions of nested values, including when you add a filterable sub-field.

## Smallest and largest values

For a sortable number or date inside a nested field, sift also stores each document's smallest and largest value. Sort and filter on them with `min()` and `max()`:

```python
.order_by(ProductIndex.variants.stock.max().desc())  # most stock in one variant first
.filter(ProductIndex.variants.stock.min() > 0)  # every variant in stock
```

This works on every backend. If you add `sortable=True` to an existing field, rebuild the index to fill these values.

## Facets that pick within one element

In a shop, the colour and size facets should find a red M variant. They shouldn't match a product with a red S variant and a blue M variant. `pick_within()` makes the selections in a nested field's facets apply to one element:

```python
ProductIndex.search("shirt").pick_within(ProductIndex.variants).facet(
    ProductIndex.variants.color.terms(multi=True).select("red"),
    ProductIndex.variants.size.terms(multi=True).select("M"),
)
```

Each facet then counts only elements that fit the selections in the other facets. With "M" selected, the colour facet counts the products that have an M variant in each colour.

Range selections work alongside values. For example, to find products with a red variant that has 1 to 4 units in stock:

```python
variants = ProductIndex.variants
stock = variants.stock.ranges([(None, 1), (1, 5), (5, None)], multi=True, stats=True)
results = (
    ProductIndex.search()
    .pick_within(variants)
    .facet(
        variants.color.terms(multi=True).select("red"),
        stock.select((1, 5)),
    )
    .execute()
)
```

The stock buckets and minimum and maximum consider only red variants. The colour counts consider only variants with 1 to 4 units in stock. Histograms and standalone stats also use only matching elements.

Search forms and `sift.SearchParams` do this by default when they have facets on two or more sub-fields of the same nested field. Sometimes the elements aren't one thing to pick. The rooms of a house are an example: one room can have a sea view and another a balcony. To turn the behaviour off, set `pick_within = []` in the form's or params' `Meta`. You can also list the names of the nested fields that should pick within one element.

When a nested field has a selection, sift runs one extra search for each facet on that field. It reads matching products in pages of up to 1,000. A product counts only once per value, even if several variants match. If the pages disagree, sift retries that facet once without the cache.

Each facet can count up to **10,000 products**, or fewer if the backend limits paging. This limit applies with the facet's own selection left out, so even a short list of hits can exceed it. If the search exceeds the limit, the total is an estimate, or the backend can't return every match, sift raises `UnsupportedFeature` rather than showing partial counts. Narrow the search with filters. For a hybrid or nearest search that can't return the full ranking, try a text-only query.

## Periods: availability and date spans

`sift.Period` is a ready-made object with a `start` and an `end` date. Both dates are inclusive. Use it for the dates a cottage is free, an event runs or an offer is valid:

```python
import datetime as dt

import python_sift as sift


class RentalIndex(sift.Index):
    title = sift.TextField()
    available = sift.NestedField(sift.Period)

    class Meta:
        name = "rentals"


stay = RentalIndex.available.covers(dt.date(2027, 7, 1), dt.date(2027, 7, 14))
RentalIndex.search("sea view").filter(stay)
```

| Filter | Finds documents with a period that |
|---|---|
| `covers(start, end)` | Includes every day from start to end. Two periods with a gap between them don't count. For overnight stays, pass the last night, which is the day before departure. |
| `overlaps(start, end)` | Includes at least one day in the range |
| `within(start, end)` | Starts and ends inside the range |

The `end` of `covers()` and `overlaps()` is optional. Without it, the filter checks the single day `start`.

In a `NestedField`, a document can have any number of periods. Each filter is then a `match()`, so it needs a backend that supports `match()`. In an `ObjectField`, a document has one period and the filters work on every backend.

Subclass `sift.Period` to add fields to each period, such as a price per night, or to use datetimes instead of dates:

```python
import python_sift as sift


class Slot(sift.Period):
    start = sift.DateTimeField(filterable=True, sortable=True)
    end = sift.DateTimeField(filterable=True, sortable=True)
    price = sift.DecimalField(filterable=True)
```

Search parameters accept periods through `python_sift.params.DateRange`. See [Search APIs](apis.md#parameters).

## See also

- [Facets](facets.md)
- [Search APIs](apis.md)
