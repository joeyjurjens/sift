---
title: Object and nested fields
description: Index structured values such as an author or a product's variants, filter within one element, and search date periods.
---

Use `ObjectField` for one structured value (an article's author) and `NestedField` for a list of them (a product's variants, a rental's free periods).

```python
import python_sift as sift


class Author(sift.Object):
    name = sift.KeywordField(filterable=True, sortable=True)
    country = sift.KeywordField(filterable=True, facetable=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True, sortable=True)


class ProductIndex(sift.Index):
    title = sift.TextField()
    designer = sift.ObjectField(Author, null=True)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "products"


ProductIndex.search("shirt").filter(ProductIndex.variants.color == "red")
ProductIndex.search().filter(ProductIndex.designer.country == "it")
```

Sub-fields are fields of the index, named by their path: `ProductIndex.designer.country` is the field `designer.country`. You search, filter, facet and sort on them like any other field, on every backend. They keep their types, so `ProductIndex.variants.stock > 0` type-checks and `ProductIndex.designer.nmae` doesn't.

## Values and documents

- **Where values come from.** The attribute with the field's name (`obj.designer`), or `source=`. Each sub-field reads from the object by its own name or `source`. A callable at the end of a path is called, so `NestedField(Variant, source="variants.all")` reads a Django related manager. A `prepare_<field>()` method can return the value instead, as a dict or any object.
- **Missing values.** An empty object needs `ObjectField(..., null=True)`. An empty nested value becomes `[]`.
- **On hits.** `hit.doc.designer` is an `Author` or `None`, and `hit.doc.variants` a list of `Variant`, with typed attributes. In JSON they're nested: `{"designer": {"name": ...}, "variants": [{...}]}`.
- **Limits.** Objects hold plain fields, not other objects. Sub-fields can't have their own `prepare_<field>()`; prepare the whole object instead.

With Django, add the related models to `Meta.related` so changes to them re-index the document, and prefetch them in `get_queryset()`.

## Filters across elements

A filter on a nested sub-field matches when any element matches, like a `ListField`. `ProductIndex.variants.color == "red"` finds products with a red variant, and the `variants.color` facet counts products per colour.

Two separate filters can be met by different elements. This finds a product with a red small variant and a blue medium one:

```python
.filter(ProductIndex.variants.color == "red", ProductIndex.variants.size == "M")
```

## Filters within one element: `match()`

To require one variant that is both red and medium, use `match()`:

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

`match()` takes filters on that field's own sub-fields, combined with `&`, `|` and `~`.

`hit.matched["variants"]` lists the matching elements, so a result can show the red M variant's image and price. `hit.matched_positions["variants"]` has their positions. A `match()` only counts for `hit.matched` when every hit must meet it: at the top level or inside `&`, not under `|` or `~`.

Support differs per backend:

| Backend | `match()` |
|---|---|
| Elasticsearch, OpenSearch | Native `nested` query |
| Solr | Native block join |
| PostgreSQL, SQLite | `EXISTS` over the JSON array |
| Typesense | Native, except negation inside `match()` and excluding a `match()` |
| Meilisearch | Not supported: Meilisearch can't filter within one array element |
| Memory | Supported |

Turning a field into a `NestedField` on an existing Elasticsearch index, or adding the first one to a Typesense collection, needs a rebuild.

## Smallest and largest values

A sortable number or date on a nested field's object also stores each document's smallest and largest value. Sort and filter by them with `min()` and `max()`:

```python
.order_by(ProductIndex.variants.stock.max().desc())  # most stock in one variant first
.filter(ProductIndex.variants.stock.min() > 0)  # every variant in stock
```

They work on every backend. Adding `sortable=True` later needs a rebuild to fill them.

## Facets that pick within one element

A shop's colour and size facets should find a red M variant, not a red S next to a blue M. `pick_within()` makes the selections on a nested field's facets hold within one element:

```python
ProductIndex.search("shirt").pick_within(ProductIndex.variants).facet(
    ProductIndex.variants.color.terms(multi=True).select("red"),
    ProductIndex.variants.size.terms(multi=True).select("M"),
)
```

Each facet then counts only elements that fit the other facets' selections. With "M" ticked, the colour facet counts products that have an M variant in that colour.

Search forms and `sift.SearchParams` do this by default when they have facets on two or more sub-fields of one nested field. Where elements aren't one thing to pick (the rooms of a house: a sea view from one room, a balcony on another), turn it off with `pick_within = []` in the form's or params' `Meta`, or list the nested field names that should pick.

**Cost:** each facet on the field with a selection takes one extra request. Its counts are exact over the first 1,000 matches.

## Periods: availability and date spans

`sift.Period` is a ready-made object with a `start` and an `end` date, both inclusive. Use it for when a cottage is free, an event runs, or an offer holds:

```python
import datetime as dt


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
| `covers(start, end)` | Holds every day from start to end. Two periods with a gap don't add up. For nights, pass the last night, the day before departure. |
| `overlaps(start, end)` | Has at least one day in the range |
| `within(start, end)` | Starts and ends inside the range |

As a `NestedField`, a document has any number of periods, and each filter is a `match()`, so it needs a backend that supports `match()`. As an `ObjectField` it's one span and works everywhere.

Subclass `sift.Period` to add fields per period, such as a price per night, or to use times instead of dates:

```python
class Slot(sift.Period):
    start = sift.DateTimeField(filterable=True, sortable=True)
    end = sift.DateTimeField(filterable=True, sortable=True)
    price = sift.DecimalField(filterable=True)
```

Forms take periods with `PeriodField` (Django) or `python_sift.params.Period`. See [Search pages](search-pages.md#form-fields).

## Next

- [Facets](facets.md)
- [Searching](searching.md)
- [Search pages](search-pages.md)
