---
title: Facets
description: Count values for a filter sidebar - terms, multi-select, ranges, histograms, stats, buckets and value groups.
---

Facets count how many matches have each value of a field. Use them for filter sidebars: "Cottage (12), Cabin (8)".

```python
results = RentalIndex.search("sea view").facet(RentalIndex.kind.terms()).execute()

for bucket in results.facets[RentalIndex.kind].buckets:
    print(bucket.value, bucket.count, bucket.selected)
```

A field needs `facetable=True` to be faceted.

## Kinds of facet

| Facet | Gives | Fields |
|---|---|---|
| `field.terms(size=10)` | The `size` most common values, with counts, most common first | keyword, number, boolean, list |
| `field.ranges([(None, 100), (100, 200), (200, None)])` | Counts per range: lower bound included, upper excluded, `None` open | number, date |
| `field.histogram(interval=50)` | Counts per fixed-width bucket. Empty buckets are left out. | number |
| `field.histogram(interval=sift.CalendarInterval.MONTH)` | Counts per day, week (starting Monday), month or year | date |
| `field.stats()` | `Stats(min, max)` over the matches, for a price slider | number, date |

```python
search = RentalIndex.search("sea view").facet(
    RentalIndex.kind.terms(size=20),
    RentalIndex.price.ranges([(None, 100), (100, 200), (200, None)], stats=True),
    RentalIndex.listed_at.histogram(interval=sift.CalendarInterval.MONTH),
)
results = search.execute()

results.facets[RentalIndex.price].buckets  # Bucket(value=(None, 100), count=4, ...)
results.facets[RentalIndex.price].stats  # Stats(min=45, max=380)
```

A search holds one facet per field. Asking for the same kind again replaces it. Ranges and stats on one field join into one result, so `.facet(price.ranges(...), price.stats())` is the same as `price.ranges(..., stats=True)`. Other kinds on one field (terms and a histogram) raise `InvalidSearch`; facet a [variant](fields.md#variants-one-value-stored-several-ways) of the field for the second.

## Selecting values

A facet selection narrows the results, as when a visitor ticks a checkbox.

```python
RentalIndex.search().facet(
    RentalIndex.kind.terms(multi=True).select("cottage", "cabin")
)
```

| Selection | Narrows the hits | This facet's own counts |
|---|---|---|
| `terms().select(...)` | Yes | Narrowed too: only the selected values remain |
| `terms(multi=True).select(...)` | Yes, to any of the selected values | Not narrowed, so visitors can tick more values |

Multi-select is what filter sidebars usually want. Selecting "cottage" still shows "cabin (8)", so the visitor can add it. Other facets are narrowed by the selection.

Ranges work the same way: `price.ranges([...], multi=True).select((None, 100))`.

## Buckets: named ranges

Buckets show number and date ranges as checkboxes with names: "Under €100 (12)", "4★ & up (136)". In Django forms and in `sift.SearchParams`, declare them per field:

```python
from django_sift.forms import searchform_factory

RentalSearchForm = searchform_factory(
    RentalIndex,
    buckets={
        "price": [
            ("Under €100", None, 100),
            ("€100 – 200", 100, 200),
            ("€200 & up", 200, None),
        ],
        "rating": [("4★ & up", 4, None), ("3★ & up", 3, None)],
    },
)
```

Each bucket is `(label, from, to)`: "from" included, "to" excluded, `None` for an open end. Visitors can tick several; hits fall in any of them. In URLs a bucket is its bounds (`?price=..100&price=200..`), so links survive relabelling. The field must be facetable.

In a hand-written form, use `FacetField(param=sift.params.Buckets(RentalIndex.price, [...]))`. In the search console, an admin can add buckets to a search page and see live counts.

## Searching within a facet's values

When a facet has too many values to list (brands, authors, tags), give it a search box:

```python
search = ProductIndex.search("running shoes").facet(
    ProductIndex.brand.terms(multi=True)
)
search.facet_values(ProductIndex.brand, "ad")
# [Bucket("Adidas", 31), Bucket("New Balance Advanced", 4)]
```

- It matches values with a word starting with the typed text, ignoring case: "bal" finds "New Balance". Values are matched as indexed, so index the text people see.
- Counts are over the search's matches. The field's own selection is ignored, so every value stays pickable.
- `size` defaults to 10, at most 100.
- **Cost:** one request. Native on Elasticsearch, OpenSearch, Meilisearch and Typesense for text and keyword fields. Elsewhere sift reads the field's 1,000 most common values among the matches and filters them, which is exact unless there are more distinct values than that.

Django search pages get this box automatically; see [sift.js](sift-js.md#facet-search-boxes).

## Value groups

Value groups show several raw values as one: "navy", "marine blue" and "sky blue" as one **Blue** checkbox. They're stored with the documents in a `<field>_grouped` field, so counts are exact.

In Django, edit them in the search console: each keyword field has a **Value groups** editor that shows every raw value, its count, and the group it lands in. See [Search console](search-console.md#value-groups).

In code:

```python
from python_sift import configuration
from python_sift.configuration import IndexSettings
from python_sift.schema.grouping import Grouping, ValueGroup

colours = Grouping(
    (
        ValueGroup("Blue", values=("navy",), contains=("blue", "marine")),
        ValueGroup("Red", contains=("red", "burgundy")),
    )
)
configuration.use(
    lambda index: (
        IndexSettings(groupings={"color": colours}) if index is ProductIndex else None
    )
)

ProductIndex.search().facet(
    ProductIndex.field("color_grouped").terms(multi=True).select("Blue")
)
```

A value goes to the group that lists it in `values`, or else to the first group with one of its `contains` words as a whole word ("blue" catches "navy blue", not "blueberry"). Case and spacing don't matter. Values in no group stay as they are. Groups change what's stored, so they need a rebuild.

## How backends count

| Backend | Terms | Multi-select, ranges, stats | Histograms |
|---|---|---|---|
| Elasticsearch, OpenSearch | Native aggregations | Native | Native |
| Solr | Native JSON facets | Native | Emulated: two requests (min and max, then ranges); numeric ones up to 100 buckets |
| PostgreSQL, SQLite, memory | One `GROUP BY` query per facet | Native | Native |
| Meilisearch | Native | Emulated: extra queries in the same multi-search request | Emulated: a second request; up to 100 buckets |
| Typesense | Native | Emulated: extra queries in the same multi-search request | Emulated: a second request; up to 100 buckets |

A multi-select range facet with a selection always takes one extra count-only query for its own counts.

## Next

- [Search pages](search-pages.md): facets in Django forms
- [Object and nested fields](nested-fields.md#facets-that-pick-within-one-element): facets that pick within one element
- [Searching](searching.md)
