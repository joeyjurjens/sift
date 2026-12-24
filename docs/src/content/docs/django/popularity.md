---
title: Popularity
description: Rank what visitors click and buy higher, with a PopularityField that the analytics app fills, or with your own numbers.
---

An index with a `PopularityField` ranks the items that visitors click and buy higher. Among results that match a search about equally well, the popular ones come first. A clearly better match still wins.

The popularity comes from the [analytics app](analytics.md). It counts which results visitors click after a search, and which results lead to a purchase, booking or sign-up. Nothing about the visitor is stored. If you have your own numbers, such as sales, [use those instead](#your-own-numbers).

## Switching it on

1. Install the [analytics app](analytics.md#installing-it), and run `python manage.py migrate`.
2. Add the field to the index:

```python title="shop/sift.py"
import django_sift as sift

from .models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    popularity = sift.PopularityField()

    class Meta:
        model = Product
```

3. Run `python manage.py sift rebuild`, so the index stores the field. Ranking by popularity starts once the rebuild has stored it. Until then searches work as usual, without it.
4. Run `python manage.py sift popularity`, so documents get the scores of the clicks and conversions recorded so far.

From then on, `prune_search_analytics` works the scores out again each day. Run it daily, as [Retention](analytics.md#retention) says. It writes the documents whose score changed.

Visitors' clicks need `data-sift-hit` markers on the results, and purchases need [`conversions.record()`](analytics.md#conversions). Without them, nothing is counted and every score stays 0. See [Clicks](analytics.md#clicks).

A document without clicks has popularity 0. Until the first `sift popularity`, every document has 0.

## How much it moves things

Popularity is a number from 0 (nobody) to 1 (the most popular). A text search multiplies each document's relevance by:

```text
1 + boost × ln(1 + popularity)
```

At the default `boost` of 0.5, the most popular document gets at most 1.35 times its score, and a document with half the top popularity gets about 1.2. That decides between similar matches, and doesn't bury a clearly better one.

| Popularity | Score multiplied by at `boost=0.5` | At `boost=1` |
|---|---|---|
| 0 | 1 | 1 |
| 0.25 | 1.11 | 1.22 |
| 0.5 | 1.20 | 1.41 |
| 1 | 1.35 | 1.69 |

Popularity only lifts text searches that are ordered by relevance, which is every search box by default. It doesn't change searches without text, searches that sort by a field, or searches with `nearest()` or hybrid search. [Pinned results](../guides/relevance.md#curations) keep their places.

The generated search forms get a **Most popular** choice in their sort menu.

## How the score is worked out

Each click and conversion earns points. Points fade with age, and the score compares them with the most popular documents of the index.

| What a visitor did | Points |
|---|---|
| Clicked the first result | 1 |
| Clicked the fourth result | 2 |
| Clicked the ninth result or lower | 3 |
| Bought, booked or signed up, recorded by your code | 10, or the number in `popularity_weights` for its kind |
| Added to the cart, reported by the browser | A fifth of what its kind is worth, 2 by default |

A click is worth the square root of its position, and at most 3. The first result is clicked for being first. A result further down is clicked for being good. Doing so also stops what ranks high from staying there for no other reason.

A visitor counts once a day for each document and each kind. A day's points halve every `popularity_half_life` days, 30 by default. Only the days of the retention period count, 90 by default.

The score is:

```text
ln(1 + points / 20) / ln(1 + top / 20), at most 1
```

A few clicks say next to nothing. Every tenfold of points counts about as much as the one before. `top` is the most points a document has, but at most five times the median of the ten most popular documents, so one document that goes viral doesn't make the rest look unpopular. It is at least 200, so nothing is popular before visitors have shown it is.

For a small shop with `top` at 200:

| Points | Score |
|---|---|
| 2 | 0.04 |
| 20 | 0.29 |
| 60 | 0.58 |
| 100 | 0.75 |
| 200 or more | 1 |

A document's score is written to the index when it changes by 0.02 or more. A change of less than that moves a search's score by at most 1%.

## Settings

Two keys of [`SEARCH_ANALYTICS`](../reference/django/settings.md#search_analytics) tune it:

```python
SEARCH_ANALYTICS = {
    "popularity_half_life": 30,
    "popularity_weights": {"purchase": 20, "add_to_cart": 5},
}
```

| Key | Default | Meaning |
|---|---|---|
| `popularity_half_life` | `30` | Days until a click or conversion counts for half |
| `popularity_weights` | `{}` | How many clicks a conversion of each kind is worth. A kind that isn't listed is worth 10. |

A conversion that a browser reported counts for a fifth of its weight. Only conversions that your own code records, with `conversions.record()`, count in full.

The field's `boost` says how much popularity counts in searches:

```python
popularity = sift.PopularityField(boost=1)
```

| `boost` | Does |
|---|---|
| `0.5` (default) | Lifts by at most 1.35 times |
| Another number, up to 1000 | A larger lift. At 1 it is at most 1.69 times. |
| `0` | Leaves searches alone. The field is still stored, so you can sort by it or boost by it in one search. |

## In one search

A search decides for itself what popularity does. One that boosts or sorts by the field is left as it is:

```python
# Popularity counts six times as much here as by default
ProductIndex.search("tent").boost(ProductIndex.popularity, weight=3)

# Popularity only separates results that match equally well
ProductIndex.search("tent").order_by(sift.score.desc(), ProductIndex.popularity.desc())

# Most popular first, whatever the match
ProductIndex.search("tent").order_by(ProductIndex.popularity.desc())
```

## Your own numbers

Popularity doesn't have to come from the analytics app. Give the field numbers from 0 to 1 yourself, in one of two ways.

`prepare_popularity()` computes a document's value, as for any [field](../guides/defining-an-index.md#where-values-come-from):

```python
class ProductIndex(sift.ModelIndex):
    popularity = sift.PopularityField()

    def prepare_popularity(self, product):
        return min(product.units_sold / 1000, 1)

    class Meta:
        model = Product
```

`use()` gives all fields one source, which is asked for a batch of documents at once. It returns the score of each id, and an id it leaves out scores 0:

```python
from python_sift.schema import popularity


def sales_scores(index, ids):
    return {
        str(row.pk): min(row.units_sold / 1000, 1)
        for row in Product.objects.filter(pk__in=ids)
    }


popularity.use(sales_scores)
```

Call `use()` where the project starts, for example in an app's `ready()`, from an app listed after `django_sift.contrib.analytics`. It replaces the analytics source, and `use(None)` removes the source. Without Django, `use()` is the only way to give popularity a source.

An index with a `PopularityField` and nothing to read it from fails its [system check](../reference/django/system-checks.md) `django_sift.E105`, and its documents can't be indexed. Outside Django the check is `sift.E105`.

## Made-up clicks

Anyone can send a click beacon, so sift limits what one can do:

- A visitor counts once a day for each document and kind.
- Only documents that exist count, and only clicks on a search that was recorded today or yesterday.
- Requests of crawlers, monitoring services and HTTP libraries aren't counted.
- A click is worth at most 3 points, whatever position it claims.
- A conversion that a browser reported is worth a fifth. The `conversion_recorded` signal tells receivers which kind it was, with its `reported` argument: `True` for conversions that your code recorded, `False` for those from the browser.
- The scale can't be stretched by one viral document, and a few clicks say next to nothing.

If the cache that tells visitors apart is unavailable, clicks aren't counted, so a cache outage can't be used to inflate a score.

## Privacy

Popularity needs counts per document per day: how many visitors clicked it, and how many points that was worth. It doesn't store who clicked, which search they typed or anything else about the visitor. The counts are removed after the retention period, with the rest of the analytics. A document's current score is kept beside them, in one row per document. To count a visitor once a day, the app keeps a keyed hash of the visitor in the cache until the day is over, as for searches. See [Privacy](analytics.md#privacy).

## What each engine does

| Engine | What popularity does |
|---|---|
| Elasticsearch, OpenSearch, Solr, PostgreSQL, SQLite, memory | Multiplies the score, as in [How much it moves things](#how-much-it-moves-things) |
| Meilisearch | Meilisearch can't boost by a value per search, so sift adds the field as its last ranking rule. Popular documents come first among matches that are equal in every other rule, including those that a `boost_if()` treats alike. |
| Typesense | Orders the matches that are equally good by popularity. It never lifts a weaker match. |

On Meilisearch the rule is part of the index's settings. Run `sift setup` for an existing index. If you set `rankingRules` in the backend's `index_settings`, they replace sift's, so add `popularity:desc` yourself. See [Meilisearch ranking](../reference/backends/meilisearch.md#ranking).

An index that ranks by a field has one more limit on Meilisearch: `boost_if()` without text can't be combined with `collapse()` or follow another `order_by()` field there.

When a search can't take the popularity boost, for example because it already has more boosts than the engine allows, the search runs without it. If the engine refuses a search because of the boost, sift logs that and runs the search again without it.

## Refreshing documents

A refresh writes whole documents, as after a save. It reads the objects from the database again.

Vectors that sift made are read back from the index when their text is the same, so a new score doesn't embed the text again. This holds for vector fields with `embed_from`, whose text comes from fields the index stores. Text from a `prepare_<vector>()` hook is embedded again for each refreshed document, so use `embed_from` where you can. Text that changed, and documents that have no vector yet, are embedded as always. A rebuild embeds everything.

A field that the engine embeds itself is written with its text:

| Engine | What a refresh does with that text |
|---|---|
| Meilisearch, Typesense | Doesn't embed the same text again |
| OpenSearch 3 and later | Skips text that is unchanged, once each index has recorded the model that made its vectors. That takes one rebuild, then `sift setup`. See [OpenSearch](../reference/backends/elasticsearch.md#opensearch-embeddings). |

After you change the embedder, rebuild the index. Until then the stored vectors are those of the old one.

An object that changes while its document is written is written once more, so a refresh never leaves an older document in place of a newer one. A refresh that fails halfway keeps the scores it didn't write for the next run, and the daily command reports the error.

## See also

- [Analytics and conversions](analytics.md)
- [Relevance](../guides/relevance.md)
- [Search pages](search-pages.md)
- [Field types](../reference/field-types.md)
- [Management commands](../reference/django/management-commands.md#popularity)
