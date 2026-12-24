---
title: Conditional ranking
description: Rank documents that match a condition higher or lower, without leaving any out.
---

`boost_if()` multiplies the relevance score of the documents that match a filter. Use it to promote products on sale, or to move sold-out ones down while still showing them.

```python
from datetime import date

import python_sift as sift


class ProductIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(filterable=True)
    on_sale = sift.BooleanField(filterable=True)
    stock = sift.IntegerField(filterable=True)
    released = sift.DateField(filterable=True)

    class Meta:
        name = "products"


results = (
    ProductIndex.search("tent")
    .boost_if(ProductIndex.on_sale == True, factor=2)
    .boost_if(ProductIndex.stock == 0, factor=0.2)
    .execute()
)
```

A factor above 1 promotes the matching documents, and a factor below 1 demotes them. It must be between 0.001 and 1000. The results, their total and the facet counts stay the same. Only the order and the scores change.

To leave documents out, use [`exclude()`](searching.md#filtering) instead.

## Reward an exact title

Store a filterable keyword [variant](fields.md) alongside the searchable title. Add these fields to the index and rebuild it:

```python
title = sift.TextField(searchable=True)
exact_title = sift.KeywordField(
    variant_of="title", filterable=True, normalizer=sift.Normalizer("lowercase")
)
```

```python
search = ProductIndex.search("tent").boost_exact(ProductIndex.exact_title, factor=3)
```

“Tent” gets three times its usual score. “Family tent” keeps its usual score. Without `factor`, the multiplier is 2. A list of keywords qualifies if any entry matches, but the boost applies only once.

The comparison uses the input before synonym expansion, with the keyword field's normalizer. It follows changes to the query, including spelling corrections. With no text or several different input texts, the boost does nothing.

## Conditions

A condition is anything `filter()` takes. Combine filters with `&`, `|` and `~`:

```python
recent = ProductIndex.released >= date(2026, 1, 1)
ours = ProductIndex.brand.any_of(["Acme", "Zed"])

ProductIndex.search("tent").boost_if(recent & ours, factor=1.5)
ProductIndex.search("tent").boost_if(~ours, factor=0.5)
```

The fields must be `filterable`. Conditions on geo fields, on [one element of a nested field](nested-fields.md#filters-within-one-element-match) and on document ids work too. In Django, so does `sift.in_queryset()`.

A backend that lacks a kind of filter, such as geo filters, refuses it as a condition as well, with `UnsupportedFeature`. Text and vector queries aren't conditions, and raise `TypeError`.

## How the score is computed

When a document matches several conditions, their factors multiply. With factors 2 and 0.2, a sold-out product on sale gets 0.4 times its score. Together they multiply a score by at most 10^24.

[`boost()`](relevance.md#ranking-boosts) can be combined with conditions:

```text
score = relevance × (1 + the sum of boost() and boost_distance() lifts) × the factor of each matching condition
```

Some searches need extra explanation:

| Search | What conditions do |
|---|---|
| Without text | Every document has a relevance of 1, so the conditions and `boost()` decide the order. |
| Sorted by fields | Nothing, unless relevance is one of the sorts. |
| With [curations](relevance.md#curations) | Pinned documents keep their places, whatever the factors are. Conditions order the documents below them. |
| Collapsed | The document with the highest score after boosting represents its group. |
| By vector | The nearest documents are picked first. Conditions then reorder them, and never add others. |
| Hybrid, merged by sift | Conditions apply to the text ranking and the vector ranking, before they are merged by position. |

A factor doesn't guarantee a place. A promoted document with a weak match can still rank below a strong match. To put chosen documents first, use a curation.

## Per backend

Elasticsearch, OpenSearch, Solr, PostgreSQL, SQLite and the memory backend apply conditions as part of the search.

Meilisearch and Typesense can't multiply a score. There sift fetches every match, checks the conditions itself and ranks the matches before it cuts out a page. This has a few consequences:

- A search with more than 10,000 matches, more than the engine's own limit, or an inexact total raises `UnsupportedFeature`. Narrow the search with filters.
- Text in conditions compares exactly. These engines ignore case in `filter()`, so `brand == "acme"` can filter a document that it doesn't boost.
- Some conditions work there that the same engine refuses in `filter()`, because sift checks them. For example, Typesense can't filter on a negated `match()` on a nested field, but `boost_if()` can use one as its condition.
- An engine's own filter nodes can't be conditions, because only the engine can run them.
- Relevance can't be combined with other sorts in `order_by()`. sift refuses this for `boost()` too.
