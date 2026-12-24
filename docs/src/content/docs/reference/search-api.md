---
title: Search API
description: The methods of a search, its results, facets, query nodes, filters and sorts.
---

This page lists the methods and attributes of searches and their results. For explanations and examples, see [Searching](../guides/searching.md).

```python
import python_sift as sift

results = (
    ArticleIndex.search("climate").filter(ArticleIndex.section == "news").execute()
)
```

## Starting a search

| Call | Returns |
|---|---|
| `Index.search(query=None, *, fields=None)` | A `Search`. `query` is text or a query node. `fields` limits and weights the searched fields. |
| `sift.MultiSearch(searches, *, weights=None)` | Several searches merged into one ranked list. See [Multiple indexes](../guides/multiple-indexes.md). |

## `Search`

A `Search` is immutable. Every method returns a new `Search`. Nothing is sent to the backend until `execute()` or another method under [Running](#running).

### Building

| Method | Does |
|---|---|
| `query(query, *, fields=None, profile=None, prefix_last=False, min_prefix_length=1)` | Set the text or query node. `profile` names a [search profile](../guides/relevance.md#search-profiles). `prefix_last=True` also matches the last word as a prefix once it reaches `min_prefix_length` ([words that are still being typed](../guides/searching.md#words-that-are-still-being-typed)). |
| `hybrid(text, vector, *, semantic_ratio=0.5)` | Text and vector relevance together |
| `filter(*nodes, **lookups)` | Add filters. All of them must hold. |
| `exclude(*nodes, **lookups)` | Leave out what matches |
| `facet(*facets)` | Count values. A search holds one facet per field, and a later one replaces an earlier one. |
| `pick_within(*nested_fields)` | Facet selections on these nested fields hold within one element |
| `order_by(*sorts)` | Sort. `sift.score.desc()` is relevance. |
| `boost(field, *, weight=1.0, half_life=None)` | Raise scores by a number field, or by a date field with `half_life`. Typesense takes one per search and orders by the value, and Meilisearch [refuses it](../guides/relevance.md#boosts-on-meilisearch-and-typesense). |
| `boost_distance(field, origin, *, half_life_km, weight=1.0)` | [Promote nearby matches](../guides/distance-ranking.md) without filtering out distant ones. Same limits as `boost()`. |
| `boost_if(condition, *, factor)` | [Multiply the score](../guides/conditional-ranking.md) of hits that match a filter. A factor below 1 demotes them. On Typesense it orders equally good matches instead. At most 5 different conditions on Meilisearch and Typesense. |
| `boost_exact(field, *, factor=2.0)` | [Multiply the score for an exact match](../guides/conditional-ranking.md#reward-an-exact-title) between the query and a filterable keyword. Same limits as `boost_if()`. |
| `collapse(field)` | Keep one hit per value of `field`. `None` turns it off. |
| `highlight(*fields, snippets=False)` | Mark matches in these fields. `snippets=True` or `sift.Snippets(size=, count=)` cuts the text into fragments. |
| `only(*fields)` | Return only these document fields |
| `similar_to(*ids, fields=None, terms=12)` | Documents with text like these documents |
| `page(number, size=None)` | Page number (from 1) and size (default 20) |
| `after(cursor)` | Continue after a cursor from `results.next_cursor` |
| `snapshot(*, keep_alive=60)` | Page over the index as it was at the first page. Elasticsearch and OpenSearch only. |
| `language(code)` | Read translated fields in this language |
| `for_keys(**keys)` | Read per-key fields for these keys, such as `customer_group="wholesale"` |
| `partition(value)` | Read one partition of a partitioned index |
| `using(alias)` | Run on another backend the index lives on |
| `cache(enabled=True, *, timeout=None)` | Skip the [result cache](../guides/caching.md), or change its timeout |
| `native(hook)` | Edit the engine's request. See [Engine features](../guides/engine-features.md#native-hooks). |
| `without_rewrites()` | Skip synonyms, stopwords, curations and custom rewriters |

### Running

| Method | Returns |
|---|---|
| `execute()`, `aexecute()` | `Results` |
| `scan(*, size=500)`, `ascan(*, size=500)` | An iterator over every hit, fetched `size` at a time by cursor |
| `suggest(text, *, fields=None, verify=False)`, `asuggest(...)` | A "did you mean" `Suggestion`, or `None`. `verify=True` returns only a correction that finds something with this search's filters and options. |
| `facet_values(field, prefix, *, size=10)`, `afacet_values(...)` | `Bucket`s of a facet whose values have a word starting with `prefix` |
| `rewritten()` | The `SearchSpec` the backend will receive |
| `get_backend()` | The backend the search runs on |

To inspect the plan before running a search, use [`explain(search)`](../guides/explaining-searches.md) from `python_sift.explain`. Pass `hits=True` to run it and inspect the scores on the requested page. `aexplain()` is the async equivalent, and `explain_results(search, results)` reports on results you already have.

## Results

| Attribute | Meaning |
|---|---|
| `hits` | A tuple of `Hit`. Iterating `results` iterates the hits. |
| `total` | Matches (groups, when collapsed) |
| `total_is_exact` | `False` where the engine estimates |
| `page`, `page_size`, `num_pages` | Paging |
| `has_next`, `has_previous` | Paging |
| `next_cursor` | The cursor to pass to `after()`. `None` after the last page. |
| `facets` | Facet results, keyed by field or field name |
| `raw` | The engine's own response |
| `from_cache` | Whether the results came from the result cache |
| `alias` | The backend that ran the search |
| `objects()`, `aobjects()` | For Django model indexes, the model instances in hit order |
| `suggest(*, verify=True)`, `asuggest(...)` | A "did you mean" `Suggestion` for the text that was searched, or `None`. It's searched for first, and returned only if that has a hit. `verify=False` skips the check. See ["Did you mean"](../guides/autocomplete.md#did-you-mean). |
| `to_json(fields=None)` | JSON-ready data. Pass `fields` so only those document fields are published. |

### `Hit`

| Attribute | Meaning |
|---|---|
| `id` | The document id. For Django model indexes, this is the primary key. |
| `doc` | The document, typed as the index, as in `hit.doc.title` |
| `score` | Relevance, or `None` without text. Not comparable across backends. |
| `highlights` | `{"field": ("safe <mark>html</mark>", ...)}` |
| `matched` | The nested elements a `match()` filter matched, by field. See [Object and nested fields](../guides/nested-fields.md). |
| `matched_positions` | The positions of those elements in the field's list |
| `to_json(fields=None)` | The hit as JSON |

### Facet results

`results.facets[ArticleIndex.section]` is a `FacetResult`:

| Attribute | Meaning |
|---|---|
| `buckets` | `Bucket(value, count, selected)` tuples. For ranges, `value` is the `(lower, upper)` pair. |
| `stats` | `Stats(min, max)`, for `stats()` and `ranges(..., stats=True)` |

## Facets

| Method | Fields |
|---|---|
| `terms(*, size=10, multi=False)` | keyword, number, boolean, list |
| `ranges(ranges, *, stats=False, multi=False)` | number, date |
| `histogram(*, interval)` | number (a width), date (a `sift.CalendarInterval`: `DAY`, `WEEK`, `MONTH`, `YEAR`) |
| `stats()` | number, date |

Call `.select(*values)` on a terms or ranges facet to select values. See [Selecting values](../guides/facets.md#selecting-values).

These methods return frozen facet requests, `sift.TermsFacet`, `sift.RangeFacet`, `sift.HistogramFacet` and `sift.StatsFacet`, which you pass to `search.facet()`. Each holds the field's name in `field`, plus its options: `size`, `multi` and `selected` on `TermsFacet`, `ranges`, `stats`, `multi` and `selected` on `RangeFacet`, and `interval` on `HistogramFacet`.

## Query nodes

| Node | Matches |
|---|---|
| `sift.Match(text, operator=sift.Operator.OR, fields=(), prefix_last=False)` | Any of the words, or all of them with `Operator.AND`. With `prefix_last=True`, the last word also matches as the start of a word. |
| `sift.Phrase(text, fields=())` | The words together, in order |
| `sift.Fuzzy(text, fields=(), distance=None)` | Words despite typos. `distance` is the largest number of edits. |
| `sift.Autocomplete(text, fields=())` | Every word, the last as a prefix |
| `sift.UserQuery(text, prefix_last=False)` | [Search box syntax](../guides/searching.md#search-box-syntax) with quotes, `-` and `or`. `prefix_last` as for `Match`, when the text ends in a plain word. |
| `sift.Everything()` | Every document |
| `sift.Pinned(ids, query)` | `query`'s results with `ids` first |
| `sift.DocumentIds(ids)` | Filter: these document ids |
| `field.nearest(vector, *, k=10)`, `field.nearest_text(text, *, k=10)` | The `k` closest vectors |

Text nodes can be combined with `&`, `|` and `~`. Filters can too.

Filters on fields build nodes too. They are in `python_sift.query.nodes`. Most code never names them, but they show up when you read a search's spec in a [rewriter](../guides/relevance.md#writing-a-rewriter):

| Node | Built by |
|---|---|
| `python_sift.query.nodes.Compare(field, op, value)` | `field == v`, `field < v` and the other comparisons. `op` is a `sift.Comparison`: `EQ`, `NE`, `GT`, `GTE`, `LT` or `LTE`. |
| `sift.GeoBox(field, top, left, bottom, right)` | `geo.within_box(top_left, bottom_right)`. `left` greater than `right` crosses the 180th meridian. |
| `sift.GeoPolygon(field, points)` | `geo.within_polygon(points)`. `points` are `(lat, lon)` corners in order, without repeating the first. |

`sift.FieldBoost(field, boost=1.0)` names a field to search in with its weight. `ArticleIndex.title.boosted(3)` makes one, and `Index.searchable_fields()` returns them.

## Filters on fields

See the [field types reference](field-types.md) for which field offers which filter.

| Expression | Lookup |
|---|---|
| `field == v`, `field != v` | `field=v` |
| `field < v`, `<=`, `>`, `>=` | `field__lt=v`, `__lte`, `__gt`, `__gte` |
| `field.range(lo, hi)` | `field__range=(lo, hi)` |
| `field.any_of(values)` | `field__in=values` |
| `field.startswith(prefix)` | `field__startswith=prefix` |
| `field.exists()` | `field__isnull=False` |
| `geo.within(point, km=)`, `geo.within_box(tl, br)`, `geo.within_polygon(points)` | |
| `nested.match(condition)` | |
| `period.covers(start, end)`, `overlaps`, `within` | |

`sift.Q(**lookups)` combines lookups with `&`, `|` and `~`.

## Searching several indexes

`sift.MultiSearch(searches)` runs several searches and merges their hits. See [Multiple indexes](../guides/multiple-indexes.md#search-several-indexes-at-once). Executing it returns `sift.MultiResults`:

| Attribute | Meaning |
|---|---|
| `hits` | `sift.MultiHit`s in merged order. Iterating over the results gives the same. |
| `parts` | Each search's own `Results`, with its facets, total and raw response |
| `total`, `total_is_exact` | Summed over the searches |
| `page`, `page_size`, `num_pages` | Paging of the merged list |

A `MultiHit` has the `index` it came from, its `hit`, the merged `score` and `search`, the position of the search that found it. `id`, `doc` and `highlights` read through to the hit. `hit.score` keeps the engine's own score.

## Sorting

| Sort | Meaning |
|---|---|
| `field.asc()`, `field.desc()` | By a sortable field |
| `sift.score.desc()` | By relevance |
| `geo.by_distance(point, *, descending=False)` | Nearest first |
| `nested.sub_field.min()`, `.max()` | By a nested field's smallest or largest value |

## Checking support

Each backend lists the features it supports. You can check them before building a search:

```python
import python_sift as sift

backend = sift.search_backends["default"]
backend.features.has(sift.Feature.TEXT_FUZZY)  # True or False
backend.features.support(
    sift.Feature.RANKING_PINNED
)  # Support.NATIVE, Support.EMULATED or None
backend.features.as_dict()  # every feature, grouped
```

## See also

- [Searching](../guides/searching.md)
- [Field types](field-types.md)
- [Exceptions](exceptions.md)
