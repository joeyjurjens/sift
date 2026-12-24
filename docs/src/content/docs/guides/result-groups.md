---
title: Grouping and diversifying results
description: Show several hits per brand, author or section with exact totals, or stop one of them from filling the first page.
---

When many of the best hits share a brand, an author or a section, a plain list shows little else. sift has three ways to spread them out:

| You want | Use | Cost |
|---|---|---|
| Only the best hit per value | [`collapse()`](searching.md#one-hit-per-group) | One request. The engine does it. |
| A section per value, with its best hits and its total | `group_hits()` | Fetches every match |
| One flat list in which the values take turns | `diversify()` | Fetches every match |

`group_hits()` and `diversify()` rank up to 10,000 matches themselves. Use `collapse()` for larger searches, or when one hit per value is enough.

## Grouping hits

```python
import python_sift as sift
from python_sift.grouping import group_hits


class ArticleIndex(sift.Index):
    title = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(sortable=True)

    class Meta:
        name = "articles"


found = group_hits(
    ArticleIndex.search("climate").page(1, size=10),
    ArticleIndex.section,
    hits_per_group=3,
)

found.total  # the number of sections with a match
for group in found:
    print(group.value, group.total)  # "Politics", 42
    for hit in group.hits:  # its 3 best hits
        print(hit.doc.title)
```

Groups are ordered by their best hit, and the hits in a group keep the search's order. This works with relevance, `order_by()`, boosts and curations.

In an order by relevance, pinned documents come first. They then lead their groups, and their groups lead the list. With `order_by()` on fields, a pin has no place of its own, and its document is sorted like the others.

The field must be facetable and hold a single value, as for `collapse()`. A document without a value is a group of its own, with `None` as its `value`.

### Pages and totals

The search's `page()` counts groups, so `page(2, size=10)` shows groups 11 to 20. `found.num_pages`, `found.has_next` and `found.has_previous` count groups too. Every total is exact.

`found.results` holds the shown hits of all groups as ordinary [results](searching.md#reading-results):

```python
found.results.total  # the number of matching documents
found.results.facets  # facets count documents
found.results.objects()  # the objects behind all shown hits, loaded at once
```

`objects()` needs an index that implements `load_objects()`. Django's `ModelIndex` does. A plain `sift.Index` like the one above raises `NotImplementedError` until you add it, so use `hit.doc` there.

Don't page with `found.results`, because its `num_pages` counts documents.

## Diversifying a list

`diversify()` returns ordinary results in another order. The best hit of each value comes first, then the second hit of each, and so on:

```python
from python_sift.grouping import diversify

results = diversify(ArticleIndex.search("climate"), ArticleIndex.section)
```

| Rank | Search order | Diversified |
|---|---|---|
| 1 | Politics 1 | Politics 1 |
| 2 | Politics 2 | Science 1 |
| 3 | Politics 3 | Sport 1 |
| 4 | Science 1 | Politics 2 |
| 5 | Sport 1 | Politics 3 |

Values take turns in the order of their best hits. Hits with the same value never change places with each other. No hit is added or left out, and every page is cut from the same order.

Pinned documents, for example from a [curation](relevance.md#curations), keep their exact places. They count as turns, so a section with two pinned articles waits until the other sections have had two.

Pinned documents come first in an order by relevance. With `order_by()` on fields they can be anywhere in the list. Hits ranked before a pinned one in the same section then keep their places too, because they could otherwise end up behind it. The rest of the section follows after the pinned one. A pin far down the list can therefore leave much of its section as it was.

## In async code

Use `agroup_hits()` and `adiversify()`:

```python
from python_sift.grouping import adiversify, agroup_hits

found = await agroup_hits(ArticleIndex.search("climate"), ArticleIndex.section)
results = await adiversify(ArticleIndex.search("climate"), ArticleIndex.section)
```

## Cost and limits

Each page fetches every match, in batches of up to 1,000 or the engine's smaller page size. Facets are counted once, with two exceptions. In vector and hybrid searches, facets with a selection are counted again for each batch, because the selection applies to the nearest documents after they are picked. With `native()` hooks, every batch sends the whole request, so that a hook always sees the same one. To make this cheaper:

- Leave long fields out with [`only()`](searching.md#returning-fewer-fields). You don't have to name the field you group by.
- Avoid `highlight()` on searches with many matches, because the engine highlights all of them.
- Turn on the [result cache](caching.md), so that later pages can reuse the batches. `results.from_cache` is `True` when every batch came from it.

sift never groups part of the matches. It raises `UnsupportedFeature` when:

- the search has more than 10,000 matches, or more than the engine's own limit. Meilisearch's total is only exact below its `max_total_hits`, so by default a search there can have at most 999 matches.
- the engine only estimates the total.
- the batches don't add up, because the index was written to in between. sift first reads them all again once, without the cache.
- the engine counts matches that it doesn't return, as some do for vector searches.

Narrow the search with filters, or use `collapse()`.

A write that leaves the total the same and repeats no hit can't be detected. If one document is removed and another added between two batches, a hit can be missing until the next search.

`after()`, `snapshot()` and `collapse()` can't be combined with grouping or diversifying, and raise `InvalidSearch`. `next_cursor` is always `None`.

## See also

- [One hit per group](searching.md#one-hit-per-group), for `collapse()`
- [Facets](facets.md), to count values without showing their hits
