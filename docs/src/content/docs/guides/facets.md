---
title: Facets
description: Count the values of a field among the matches, for filter sidebars, price sliders and date histograms.
---

A facet counts how many matches have each value of a field. Filter sidebars use facets to show options such as "Cottage (12)" and "Cabin (8)".

This page covers the kinds of facet, selecting values, named ranges, searching within a facet's values and value groups.

## Faceting a field

Declare the field with `facetable=True`, then ask for a facet with `facet()`:

```python
import python_sift as sift


class RentalIndex(sift.Index):
    title = sift.TextField()
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    listed_at = sift.DateField(filterable=True, facetable=True)

    class Meta:
        name = "rentals"


results = RentalIndex.search("sea view").facet(RentalIndex.kind.terms()).execute()

for bucket in results.facets[RentalIndex.kind].buckets:
    print(bucket.value, bucket.count, bucket.selected)
```

Each facet result has a tuple of buckets. A bucket has a `value`, a `count` and a `selected` flag.

Selected values stay visible even outside the most common `size` values. If an engine omits their counts, Typesense searches up to 10,000 buckets and Meilisearch reads the facet field from up to 10,000 documents within its result window. If that still leaves a count unknown, sift raises `UnsupportedFeature`. Run `sift setup` on existing Meilisearch indexes to order buckets by frequency before the server applies its limit.

## Kinds of facet

| Facet | Gives | Fields |
|---|---|---|
| `field.terms(size=10)` | The `size` most common values with their counts, most common first | Keyword, number, boolean, list |
| `field.ranges([(None, 100), (100, 200), (200, None)])` | A count per range | Number, date |
| `field.histogram(interval=50)` | A count per bucket of a fixed width | Number |
| `field.histogram(interval=sift.CalendarInterval.MONTH)` | A count per day, week, month or year | Date |
| `field.stats()` | The smallest and largest value among the matches, as `Stats(min, max)` | Number, date |

A range includes its lower bound and excludes its upper bound. `None` leaves an end open. For a nested field, one value must meet both bounds. A product with variants priced at 10 and 30 doesn't count in the 15–25 range and won't appear when you select it.

Histograms leave out empty buckets. Calendar weeks start on Monday.

Stats are useful for a price slider, to know where the slider starts and ends.

Several facets can be requested at once:

```python
import python_sift as sift

search = RentalIndex.search("sea view").facet(
    RentalIndex.kind.terms(size=20),
    RentalIndex.price.ranges([(None, 100), (100, 200), (200, None)], stats=True),
    RentalIndex.listed_at.histogram(interval=sift.CalendarInterval.MONTH),
)
results = search.execute()

results.facets[RentalIndex.price].buckets  # Bucket(value=(None, 100), count=4, ...)
results.facets[RentalIndex.price].stats  # Stats(min=45, max=380)
```

For a range facet, each bucket's `value` is the `(lower, upper)` pair.

### One facet per field

A search holds one facet per field. Asking for the same kind of facet again replaces the earlier one.

Ranges and stats on the same field are joined into one result. `.facet(price.ranges(...), price.stats())` is the same as `price.ranges(..., stats=True)`.

Other combinations on one field, such as terms and a histogram, raise `InvalidSearch`. To facet the same value in a second way, facet a [variant](fields.md#variants-one-value-stored-several-ways) of the field.

## Selecting values

When a visitor ticks a value in a filter sidebar, the results should narrow to that value. Use `select()` on the facet:

```python
RentalIndex.search().facet(
    RentalIndex.kind.terms(multi=True).select("cottage", "cabin")
)
```

A selection always narrows the hits and the other facets' counts. What happens to the facet's own counts depends on `multi`:

| Selection | Hits | The facet's own counts |
|---|---|---|
| `terms().select(...)` | Narrowed to the selected values | Narrowed too, so only the selected values remain |
| `terms(multi=True).select(...)` | Narrowed to any of the selected values | Not narrowed |

Filter sidebars usually want multi-select. When a visitor selects "cottage", the sidebar still shows "cabin (8)", so they can select it as well.

Range facets work the same way:

```python
RentalIndex.price.ranges([(None, 100), (100, 200)], multi=True).select((None, 100))
```

## Buckets: named ranges

Buckets show number and date ranges as checkboxes with a label, such as "Under €100 (12)" or "4 stars and up (136)". You declare them on [search parameters](apis.md#declaring-parameters), not on the search itself.

Each bucket is a `(label, from, to)` tuple. The "from" value is included and the "to" value is excluded. `None` leaves an end open.

```python
import python_sift as sift


class RentalParams(sift.SearchParams):
    q = sift.params.Query()
    price = sift.params.Buckets(
        RentalIndex.price,
        [
            ("Under €100", None, 100),
            ("€100 to €200", 100, 200),
            ("€200 and up", 200, None),
        ],
    )

    class Meta:
        index = RentalIndex
```

`SearchParams.for_index()` takes the same declarations as a `buckets` argument, keyed by field name.

Visitors can tick several buckets, and hits fall in any of them. The field must be facetable.

Django search forms take buckets too, and admins can add them in the search console. See [Generating a form from the index](../django/search-pages.md#generating-a-form-from-the-index).

In URLs a bucket is written as its bounds, for example `?price=..100&price=200..`. Links keep working when you change a label.

## Searching within a facet's values

Some facets have too many values to list, such as brands, authors or tags. `facet_values()` finds the values that match what a visitor types, so you can give the facet its own search box:

```python
search = ProductIndex.search("running shoes").facet(
    ProductIndex.brand.terms(multi=True)
)
search.facet_values(ProductIndex.brand, "ad")
# [Bucket("Adidas", 31), Bucket("New Balance Advanced", 4)]
```

A value matches when one of its words starts with the typed text. Case is ignored, so "bal" finds "New Balance". Values are matched as they were indexed, so index the text that people see.

The counts are over the search's matches. The field's own selection is ignored, so every value can still be picked.

With `pick_within()`, values must occur on an element that satisfies the other selections in its group. If a shirt has a small red variant and a medium blue one, looking up colours with medium selected finds blue only. This reads up to 10,000 matching documents, just like the grouped facet counts.

`size` sets how many values are returned. It defaults to 10 and can be at most 100.

Elasticsearch and OpenSearch use a prefix pattern. If it can't express the prefix, shard counts remain uncertain or too few matches survive word-boundary checks, sift reads up to ten pages of 1,000 distinct values. Memory filters the counts before choosing the most common matches. SQLite and PostgreSQL stream one ordered set of counts. Solr reads pages of 1,000 values until enough match or it reaches the end.

On Typesense, sift checks the most frequent 1,000 values and asks for up to 10,001 when needed to settle the order. On Meilisearch it checks the facet distribution. If that reaches `max_values_per_facet`, sift counts the values from the matching documents instead, up to 10,000 documents and below `max_total_hits`. If a fallback can't establish the top matches, sift raises `UnsupportedFeature` rather than treating an incomplete list as exhaustive.

To show matching values as JSON, pass them to a facet parameter's [`describe_buckets()`](apis.md#generating-parameters-and-documentation).

## Hierarchical facets

Use `sift.HierarchyField()` for categories with parents. Supply a path like `"Home/Lighting/Lamps"` or a list of paths per document. When indexing, sift stores each path and every parent once. A lamp filed under two lighting categories counts once under Lighting. A document can also belong directly to Home.

```python
class ProductIndex(sift.Index):
    categories = sift.HierarchyField()

    class Meta:
        name = "products"


categories = ProductIndex.categories
results = ProductIndex.search().facet(categories.hierarchy("Home/Lighting")).execute()
for branch in categories.tree(results):
    print(branch.label, branch.count)
    for child in branch.children:
        print(child.path, child.count, child.selected)
```

`hierarchy()` without arguments shows all branches. Give one or more paths to find documents in any of them, including their descendants. Counts still show other branches. Use `.filter(categories == "Home")` to restrict the counts as well. Each branch has `path`, `label`, `count`, `selected` and `children`. Siblings appear by descending count, then path.

Paths are case-sensitive. `/` separates levels, spaces around it are trimmed and no level may be empty. A path can have up to 64 levels. Rebuild after adding the field.

`hierarchy(size=1000)` asks for one extra bucket to detect missing paths. The size counts parents too. `tree()` raises `UnsupportedFeature` if there are more paths, or if the counts reach the engine's own limit, such as Meilisearch's `max_values_per_facet`. Raise the limit or narrow the search rather than displaying a partial tree.

On Meilisearch a hierarchy search also reads the index's faceting settings. The results keep that limit, so raising it later doesn't make a cached partial tree look complete.

## Value groups

A value group shows several raw values as one. For example, "navy", "marine blue" and "sky blue" can all appear as one **Blue** checkbox.

Groups are applied when documents are indexed. Each document stores the grouped value in a separate `<field>_grouped` field, so counts are exact. Because groups change what's stored, changing them needs a rebuild.

Define groups with a `Grouping` and supply them through index settings:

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

A value goes to the group that lists it in `values`. Otherwise it goes to the first group that has one of its `contains` words as a whole word. "blue" catches "navy blue" but not "blueberry". Case and spacing don't matter. Values that fall in no group are kept as they are.

## How values look

A facet value can show with a label, a colour, an image or a symbol. Looks say how. They belong to search parameters and forms, not to the index, and changing them needs no rebuild. Pass them to a facet parameter's `looks`:

```python
import python_sift as sift


class ProductSearch(sift.SearchParams):
    colour = sift.params.Facet(
        ProductIndex.colour,
        looks=[sift.Labels({"navy": "Navy blue"}), sift.ColourNames()],
    )
    origin = sift.params.Facet(ProductIndex.origin, looks=[sift.Flags()])
    brand = sift.params.Facet(
        ProductIndex.brand,
        looks=[sift.Images({"acme": "/logos/acme.svg"}), sift.Symbols({"eco": "♻"})],
    )

    class Meta:
        index = ProductIndex
```

`to_json()` and `describe_buckets()` then add the looks to each value, such as `{"value": "navy", "label": "Navy blue", "colour": "#000080", ...}`.

| Look | Kind | Gives |
|---|---|---|
| `sift.Labels(values)` | `label` | Text shown for values, from a dict or a function. A facet's `labels=` is short for this. |
| `sift.Colours(values)` | `colour` | Colours such as `#1e40af`, for swatches |
| `sift.ColourNames()` | `colour` | Colours read from the values' names, as CSS names them: "Sky blue" is `skyblue`. Names CSS doesn't have, such as "Burgundy", get the colour of their family. |
| `sift.Images(values)` | `image` | Image URLs, such as brand logos |
| `sift.Symbols(values)` | `symbol` | A short symbol shown before a value, such as an emoji |
| `sift.Flags()` | `symbol` | Flag emoji for country codes. `Flags(languages=True)` reads language codes, such as "en-GB". |

When several looks of one kind know a value, the first wins, so put specific looks before general ones. To add a kind of your own, subclass `sift.Look`, set `kind` and implement `of(value)`, which returns the value's look or `None`.

In Django, admins can set looks per value in the search console. See [How values look](../django/search-console.md#how-values-look).

## How backends count

| Backend | Terms | Multi-select, ranges, stats | Histograms |
|---|---|---|---|
| Elasticsearch, OpenSearch | Native aggregations | Native | Native |
| Solr | Native JSON facets | Native | Emulated with two requests, one for the minimum and maximum and one for the ranges. Number histograms have at most 100 buckets. |
| PostgreSQL, SQLite, memory | One `GROUP BY` query per facet | Native | Native |
| Meilisearch | Native | Emulated with extra queries in the same multi-search request | Emulated with a second request, at most 100 buckets |
| Typesense | Native | Emulated with extra queries in the same multi-search request | Emulated with a second request, at most 100 buckets |

A multi-select range facet with a selection always needs one extra count-only query for its own counts.

## See also

- [Object and nested fields](nested-fields.md#facets-that-pick-within-one-element), for facets that pick within one element
- [Searching](searching.md)
- [Search console](../django/search-console.md#value-groups), where Django admins edit value groups and buckets
