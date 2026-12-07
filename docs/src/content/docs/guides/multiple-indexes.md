---
title: Multiple indexes
description: Search several indexes in one result list, keep an index on several backends, and split an index into partitions.
---

This page covers three ways of working with more than one index: searching several indexes at once, storing one index on several backends, and splitting one index into partitions.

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
    print(hit.index, hit.id, hit.doc, hit.highlights, hit.score)

results.total  # the totals of the searches, added up
results.parts[1].facets[EventIndex.venue]  # each search keeps its own facets
results.to_json({"articles": ["title"], "events": ["title", "starts_at"]})
```

`hit.index` is the index class the hit came from. `to_json()` takes the fields to publish per index, keyed by index name.

### How hits are merged

Scores from different indexes can't be compared, so sift merges the hits by reciprocal rank fusion. The hit at position `r` in a search gets the score `weight / (60 + r)`. The best hits of each search come first, taking turns.

Each search runs as it would on its own, with its own backend, filters, facets and sorting. The searches can run on different backends.

### Paging

To fill page `n`, each search fetches its first `n × size` hits, so deep pages cost more. Pages stop at the first 1,000 hits, and a page beyond that raises `InvalidSearch`. Cursors aren't supported and raise `InvalidSearch` as well.

In async code, `await multi.aexecute()` runs the searches concurrently.

If searches need to be limited per user, build each one from a search that is already limited. See [Security](security.md#scope-searches-per-user).

## One index on several backends

List several backend aliases in `Meta.backends`. Writes go to all of them. Searches run on the first one, unless you pick another with `using()`:

```python
class ArticleIndex(sift.Index):
    title = sift.TextField()

    class Meta:
        name = "articles"
        backends = ("site", "default")


ArticleIndex.search("climate")  # runs on "site"
ArticleIndex.search("climate").using("default")
```

This lets you move to another engine without downtime. Add the new backend, rebuild the index on it, then put it first.

## Partitions: one index per value

A partitioned index is one index class that is stored as several indexes, one for each value. You can partition by region, by customer or by language.

```python
class ProductIndex(sift.Index):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        name = "products"
        partitions = sift.Partitions(("eu", "us", "asia"))


ProductIndex.search("kettle").partition("eu")
ProductIndex.in_partition("eu")  # the index class for that partition
```

`sift.Partitions` takes a tuple of values, or a function that returns them. Pass a tuple rather than a list, because anything else is called as a function. With a function, the partitions can come from a database, and the function is called each time sift needs the partitions:

```python
partitions = sift.Partitions(load_customer_codes)
```

Each value becomes part of an index name, so it may only contain letters, digits, `-` and `_`.

### Storage

Each partition is a separate index in the engine, named `<index>__<value>`. It has its own settings and statistics.

### Writing

`python_sift.indexing` writes to every partition. So do django-sift's automatic syncing, its jobs and `manage.py sift`.

Each object is prepared once for every partition. `prepare_<field>()` methods can read the current partition as `self.partition`. To leave an object out of a partition, handle it in `prepare_<field>()` or `get_documents()`.

### Searching

A search on a partitioned index must pick a partition with `partition(value)`. A search that doesn't is refused with `InvalidSearch`, so a search can't read another customer's data by accident.

To let searches without a partition read one, give the partitions a default: `sift.Partitions(("eu", "us", "asia"), default="eu")`.

When the partitions are languages, a search picks its language's partition by default.

### Adding a partition

A new value means a new index, which has to be created and filled. In Django, run `manage.py sift setup` to create it, and fill it with `manage.py sift rebuild` or `indexing.update`. Without Django, use `python_sift.indexing`.

### In the search console

django-sift's search console counts the documents of every partition, and its search preview lets you pick a partition. Settings made in the admin, such as fields, profiles and synonyms, apply to all partitions alike.

### Cost

Every change is written once per partition, and each partition is an extra index to run. On Elasticsearch and OpenSearch, that means more shards and memory.

Prefer one shared index with a filter, unless the partitions really need separate storage or settings. See [Customer catalogs](customer-data.md).

For languages, `Meta.translations = sift.Translations("partitions")` creates the partitions for you. See [Languages](languages.md#an-index-per-language).

## See also

- [Customer catalogs and per-customer values](customer-data.md)
- [Languages](languages.md)
- [Choosing a backend](../start/choosing-a-backend.md)
