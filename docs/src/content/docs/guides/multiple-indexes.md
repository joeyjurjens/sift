---
title: Multiple indexes
description: Search several indexes in one result list, keep an index on several backends, and split an index into partitions.
---

## Search several indexes at once

A site-wide search box often searches articles, events and pages together. `MultiSearch` runs several searches and merges their hits into one ranked list:

```python
import python_sift as sift

results = (
    sift.MultiSearch(
        (
            ArticleIndex.search("climate"),
            EventIndex.search("climate").filter(EventIndex.starts_at >= today),
        ),
        weights=(1, 0.5),  # optional: favour articles
    )
    .page(1, size=20)
    .execute()
)

for hit in results:
    hit.index, hit.id, hit.doc, hit.highlights, hit.score
results.total  # the searches' totals added up
results.parts[1].facets[EventIndex.venue]  # each search keeps its own facets
results.to_json({"blog.article": ["title"], "events": ["title", "starts_at"]})
```

- **Merging.** Scores from different indexes aren't comparable, so hits are merged by reciprocal rank fusion: the hit at position `r` of a search scores `weight / (60 + r)`. Each search's best hits come first and alternate.
- **Each search runs as usual**, with its own backend, filters, facets and sorting. The searches can be on different backends.
- **Paging.** To fill page `n`, each search fetches its first `n × size` hits, so deep pages cost more. Pages stop at the first 1,000 hits, and cursors aren't supported; both raise `InvalidSearch`.
- **Async.** `await multi.aexecute()` runs the searches concurrently.
- **Scoping.** Build each search from one your view scoped for the user.

## One index on several backends

List several aliases in `Meta.backends`. Writes go to all of them. Searches use the first, unless you pick another with `.using()`:

```python
class ArticleIndex(sift.ModelIndex):
    ...

    class Meta:
        model = Article
        backends = ("site", "default")


ArticleIndex.search("climate")  # runs on "site"
ArticleIndex.search("climate").using("default")
```

Use it to move to another engine without downtime: add the new backend, rebuild it, then put it first.

## Partitions: one index per value

A partitioned index is one index class stored as several indexes, one per value: per language, per customer, per region.

```python
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        model = Product
        partitions = sift.Partitions(("eu", "us", "asia"))


ProductIndex.search("kettle").partition("eu")
ProductIndex.in_partition("eu")  # that partition's index class
```

`sift.Partitions` takes a list of values, or a function that returns them, so partitions can come from the database:

```python
partitions = sift.Partitions(
    lambda: [c.code for c in Customer.objects.filter(own_catalog=True)]
)
```

- **Storage.** Each partition is an index of its own in the engine, named `<index>__<value>`, with its own settings and statistics.
- **Writing.** `python_sift.indexing`, Django's syncing, jobs and `manage.py sift` write every partition. Each object is prepared once per partition, and `prepare_<field>()` methods see the partition as `self.partition`. Leave objects out of a partition in `prepare_<field>()` or `get_documents()`.
- **Searching.** A search on a partitioned index must pick a partition with `.partition(value)`. One that doesn't is refused with `InvalidSearch`, so a search can't silently read another customer's data. Partitions by language pick the search's language by default.
- **New partitions.** A new value is a new index: run `manage.py sift setup` and fill it with `sift rebuild` or `indexing.update`.
- **The console** counts every partition's documents and lets the search preview pick one. Admin settings (fields, profiles, synonyms) apply to all partitions alike.

**Cost:** every change is written once per partition, and each partition is an index to run (shards and memory on Elasticsearch and OpenSearch). Prefer one shared index with a filter unless partitions really need separate storage or settings. See [Customer data](customer-data.md).

For languages, `Meta.translations = sift.Translations("partitions")` makes the partitions for you. See [Languages](languages.md#an-index-per-language).

## Next

- [Customer catalogs and per-customer values](customer-data.md)
- [Languages](languages.md)
- [Choosing a backend](../start/choosing-a-backend.md)
