---
title: Searching
description: Text queries, filters, sorting, pagination, highlighting and results.
---

This page covers building and running a search: text queries, filters, sorting, pagination, highlighting and reading the results.

The examples use this index. Other examples on the page use similar indexes for listings and products.

```python
import python_sift as sift


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    section = sift.KeywordField(filterable=True, facetable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    author = sift.KeywordField(filterable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "articles"
```

## Running a search

A search starts from the index. You add text, filters and other options by chaining methods. Nothing is sent to the backend until you call `.execute()`.

```python
import python_sift as sift

results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.section == "politics")
    .exclude(ArticleIndex.tags.any_of(["opinion", "sponsored"]))
    .order_by(sift.score.desc(), ArticleIndex.published_at.desc())
    .highlight(ArticleIndex.body, snippets=True)
    .page(2, size=20)
    .execute()
)
```

A search is immutable. Every method returns a new search, so you can build a base search once and derive others from it:

```python
published = ArticleIndex.search().filter(ArticleIndex.section != "drafts")
latest = published.order_by(ArticleIndex.published_at.desc())
about_climate = published.query("climate")
```

In async code, use `await search.aexecute()`. See [Sync and async](#sync-and-async) for the other async methods.

## Text queries

Pass text to `search()` to match it in every searchable field. Each field counts with the `boost` it was declared with.

```python
ArticleIndex.search("climate")
```

To search only some fields, or to weigh them differently for one search, pass `fields`. The boosts you give there replace the declared ones.

```python
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(3), ArticleIndex.body]
)
```

Plain text matches any of the words. For other kinds of matching, pass a query node:

```python
import python_sift as sift

ArticleIndex.search(sift.Match("climate policy", operator=sift.Operator.AND))
ArticleIndex.search(sift.Phrase("climate policy"))
ArticleIndex.search(sift.Fuzzy("climte"))
ArticleIndex.search(sift.Autocomplete("climate pol"))
```

| Query | Matches |
|---|---|
| Plain text, `Match` | Any of the words with `Operator.OR` (the default), or all of them with `Operator.AND` |
| `Phrase` | The words next to each other, in order |
| `Fuzzy` | Words within a small number of typos |
| `Autocomplete` | Every word, with the last one as a prefix. "climate pol" finds "Climate policy". See [Autocomplete](autocomplete.md). |

Text queries can be [combined](#combining-text-queries) with `&`, `|` and `~`, for example `sift.Phrase("climate policy") | sift.Fuzzy("klimate")`.

Meilisearch and Typesense also tolerate typos in plain text queries. On SQLite and on PostgreSQL by default, sift finds the indexed words within a typo or two of each typed word.

### Combining text queries

`&` needs both queries to match, `|` either of them, and `~` leaves out what a query matches:

```python
import python_sift as sift

ArticleIndex.search(sift.Match("climate") & ~sift.Phrase("carbon tax"))
ArticleIndex.search(sift.Phrase("climate policy") | sift.Autocomplete("emiss"))
```

Queries can be nested, and work with filters, facets, sorting, pins and pages like any other query. Put conditions on fields in `filter()`. To mix text and vectors, use [hybrid search](vectors.md).

Most engines combine queries themselves. Meilisearch and Typesense take one query string per search, so sift searches each query separately and combines every match. A result's score adds up those of the queries it matches, and `~` adds nothing to it. This works as follows:

- **Any of several words.** `Match("red linen")` inside a combination finds everything with "red" or "linen", in one search per word. Alone, these engines leave out words only when they find little.
- **`~` leaves out everything the query finds alone.** That includes words the engine reads as typos: `~sift.Match("orange")` can also leave out "oranges". `~sift.Phrase("orange")` leaves out only that word.
- **Limits.** Each query can have up to 10,000 matches, or fewer than `max_total_hits` on Meilisearch (1,000 by default). With `&`, a query with more matches is looked up among those of the others, so `sift.Match("linen") & ~sift.Match("the")` works. Typesense can't look up `Fuzzy` that way. If no query is specific enough, sift raises `UnsupportedFeature` instead of leaving out matches.
- **Only `~`.** A query such as `~sift.Match("linen")` starts from every document, so the limit applies to all documents that pass the filters.
- **One text over named fields.** When `|` joins queries with the same text that all name their `fields`, they are read as a [search profile](relevance.md#profiles-on-meilisearch-and-typesense). Over text fields that is one query, without these limits, and it matches phrases as words.

The searches run one after another. If the index is written to in between, a result can reflect both states.

### Typo rules

Engines differ in how long a word must be before a typo is forgiven: Elasticsearch, OpenSearch, Solr, SQLite and the memory backend allow one typo from 3 letters and two from 6, Meilisearch from 5 and 9, and Typesense from 4 and 7. `sift.Typos` sets the rules once for every engine:

```python
import python_sift as sift


class ProductIndex(sift.Index):
    title = sift.TextField()

    class Meta:
        name = "products"
        typos = sift.Typos(one_from=5, two_from=None, exact={"ikea"})


ProductIndex.search(sift.Fuzzy("lmap"))  # the index's rules
ProductIndex.search(sift.Fuzzy("lmap", typos=sift.Typos(one_from=3)))  # this search's
```

| `sift.Typos` | Means |
|---|---|
| `one_from` | Letters a word needs before one typo is forgiven. The default is 4. |
| `two_from` | Letters it needs before two are. The default is 8. `None` forgives one at most. |
| `numbers` | Whether words with digits, such as "v8" or "2024", may have typos. Off by default. |
| `exact` | Words never read as a typo of another, such as brand names close to common words |

The rules apply to `Fuzzy` queries and to profile fields that match with `sift.Matching.FUZZY`. Without rules, each engine keeps its own.

| Engine | Index rules | Rules for one search | `exact` |
|---|---|---|---|
| Elasticsearch, OpenSearch, Solr, memory | Yes | Yes | Yes |
| SQLite, PostgreSQL by default | Yes, by sift | Yes, by sift | Yes |
| Typesense | Yes | Yes | Refused |
| Meilisearch | Yes, stored in the index | Refused | Yes |
| PostgreSQL with `fuzzy` | Approximated | Approximated | Yes |

Meilisearch keeps typo rules per index and forgives typos in every search, so its rules apply to plain text too. A search that asks for other rules raises `UnsupportedFeature`. When the rules change, `backend.set_typos(index, rules)` stores them without a rebuild. Typesense can't keep chosen words exact. With `fuzzy` enabled, PostgreSQL compares words by trigram similarity, which doesn't count typos: words that may have none must match as typed, and the others match when they look alike enough.

SQLite counts typos against FTS5's list of indexed words. With a stemming tokenizer such as `porter`, that list holds stems, which typed words are compared with as typed: "lamps" is one letter from the stem "lamp".

In a profile on Typesense, only the fields that match with `FUZZY` forgive typos.

### How many of the words a result needs

Plain text finds results with any of the words, and those with more of them rank higher. `Operator.AND` asks for every word. In between, `at_least` asks for some of them:

```python
import python_sift as sift

sift.Match("red linen summer dress", at_least=2)  # two of the four
sift.Match("red linen summer dress", at_least=0.75)  # three in four, rounded down
sift.Match("red linen summer dress", at_least=-1)  # all but one
```

sift never asks for fewer than one word or more than there are. A search for two words with `at_least=-1` needs one of them.

With `relax=True`, a search that finds nothing drops its last word and searches again, until something is found or one word is left. "blue linen shirt xl" still finds the blue linen shirts when no shirt has "xl". It works with `Operator.AND` and with `at_least`:

```python
sift.Match("blue linen shirt xl", operator=sift.Operator.AND, relax=True)
```

| Engine | `at_least` | `relax` |
|---|---|---|
| Elasticsearch, OpenSearch | Native (`minimum_should_match`) | sift searches again |
| Solr | Native (`mm`) | sift searches again |
| PostgreSQL, SQLite, memory | sift counts the matched words in the query | sift searches again |
| Meilisearch | sift counts the matched words in the hits | Native (`matchingStrategy: last`) |
| Typesense | sift counts the matched words in the hits | Native (`drop_tokens_threshold`) |

On Meilisearch and Typesense, sift searches each word separately and counts how many searches found each document. More matched words rank first unless you choose another order. This takes one or more requests per word. Synonym rules that need several words together don't apply.

sift fetches every match of each word, up to 10,000 per word or the engine's smaller limit. On Meilisearch a word must have fewer matches than `max_total_hits`, so 999 at most by default. A more common word is looked up among the matches of the other words. It counts toward the required number of words but doesn't break ranking ties. For example, "the red linen dress" with `at_least=3` works when "the" and "red" are very common. If the common words are enough by themselves, sift raises `UnsupportedFeature` instead of leaving out matches. Narrow the search with filters, ask for more of the words, or raise `max_total_hits` on Meilisearch. If counts change between requests, sift retries once without caching.

Facets, selections and sorting cover all the results. The ids of the results go to the engine at most 1,000 at a time (999 with the default `max_total_hits` on Meilisearch), so a search with more results takes more requests. For text sorts and Typesense distance sorts, sift merges sorted batches by asking the engine to compare their leading hits. Meilisearch can group nearby distances differently in each batch, so sift orders combined matches by great-circle distance from their stored coordinates instead. When sorting by both distance and text on Meilisearch, put distance first.

When combining batches, sift rereads the matching field for each capped terms facet (every terms facet on Meilisearch), so values that are rare in each batch can still rank first overall. [Searching facet values](facets.md#searching-within-a-facets-values) counts directly on up to 10,000 combined matches and refuses larger sets.

Meilisearch reads only the first ten words of an ordinary query. For longer `Match`, `Fuzzy` and `Autocomplete` searches, sift combines word searches under the same limits so later words still count. A quoted phrase stays together.

When `at_least` and `relax=True` are combined on these engines, sift searches again without the last word only when nothing qualifies. Without `at_least`, Meilisearch and Typesense relax natively. They then also fill the page with results for fewer words, where sift's own relaxing stops at the first search that finds something.

A search profile sets both for the text searches that use it. See [Search profiles](relevance.md#search-profiles).

### Missing or extra spaces

`sift.Match("icecream", split_join=True)` also looks for "ice cream". In the other direction, `sift.Match("milk shake", operator=sift.Operator.AND, split_join=True)` also looks for "milkshake".

Meilisearch already tries changes of spacing. Typesense uses `split_join_tokens=always`. These engine rules apply to ordinary text, not separately filtered analyzer tokens or whole keyword values. With `at_least`, sift also checks up to 12 joined pairs on these engines. On the other backends sift adds up to 12 alternatives to the same query. Each changes one boundary: joining neighboring words or splitting a word of 4–24 letters into a phrase with at least two letters on each side. Split phrases use complete words even with `prefix_last`. An alternative still needs enough of the other words to meet `at_least` or `AND`. This costs more at search time but needs no rebuild.

### Words that are still being typed

Plain text matches whole words, so "trai" finds nothing. On a page that searches while someone types, the last word is often unfinished. Pass `prefix_last=True` to also match the last word as the start of a word:

```python
import python_sift as sift

ArticleIndex.search().query("night trai", prefix_last=True)
ArticleIndex.search(sift.Match("night trai", prefix_last=True))
```

"night trai" now finds articles with "train", "trains" or "trail". Only the last word is matched this way. The other words match as usual: in "nig train", "nig" doesn't match "night".

A whole word ranks above words it only starts. When someone has typed "train", an article with "train" comes before one with "training".

[Highlights](#highlighting) mark only what was typed of a word that matched as a start: "hen" shows "Lars <mark>Hen</mark>riksen", and "night trai" shows "<mark>night</mark> <mark>trai</mark>n". A word that matched whole stays marked whole. Case and accents don't count, so "zo" marks "<mark>Zo</mark>ë". A word that is the typed word with an ending such as "s", "ed" or "ing", like "runs" or "running" for "run", is marked whole, because engines that store stems match it as the same word. This works the same on every backend.

The rest of the search works as it does for plain text. The text is read with the index's `main` [search profile](relevance.md#search-profiles), or the `profile` or `fields` you pass. Synonyms apply to every word, and a synonym of the last word is matched whole. A last word that is a stopword is matched whole too, so "cabin the" doesn't find every word that starts with "the".

`UserQuery(text, prefix_last=True)` does the same for [search box syntax](#search-box-syntax), when the text ends in a plain word. A last word in quotes, or one excluded with `-`, is matched whole.

To avoid expanding very short prefixes, use `search.query(text, prefix_last=True, min_prefix_length=3)` or `Query(min_prefix_length=3)` on a search form. `"go"` can still match the word "go", but won't expand to "golf". The minimum applies to the last word, including for `search.query(sift.Autocomplete(text), min_prefix_length=3)`. Autocomplete still requires every word.

On fields with a language, the engines compare the start of a word with the stored words, and PostgreSQL, Elasticsearch, OpenSearch and Solr store stems. A partly typed word that is longer than its stem may then find nothing until it's complete: "runni" doesn't find "running", which is stored as "run".

Search parameters (`sift.params.Query`) and Django's `QueryField` turn `prefix_last` on by default, because their text comes from a search box. See [Search APIs](apis.md#declaring-parameters).

`prefix_last` is different from [autocomplete](autocomplete.md). `Autocomplete` requires every word and reads the index's autocomplete fields, which suits a dropdown of suggestions. `prefix_last` keeps plain text matching: any of the words, the fields and weights of the search's profile, and its ranking. It suits a results page.

### Search box syntax

`sift.UserQuery` reads text the way people type it into a search box:

```python
import python_sift as sift

ArticleIndex.search(sift.UserQuery('climate "carbon tax" -opinion'))
```

| Typed | Means |
|---|---|
| `climate policy` | Both words |
| `"carbon tax"` | The phrase |
| `-opinion`, `-"press release"` | Not this word or phrase |
| `cabin or cottage` | Either word |

Anything else is read as plain words. Meilisearch and Typesense read quotes and `-` themselves. For `or`, sift [combines the alternatives](#combining-text-queries) on those engines, with the same limits as an explicit combination. For example, `forest cabin or cottage` requires “forest” and either “cabin” or “cottage”.

Search parameters turn this on with `python_sift.params.Query(syntax=True)`.

## Trying another query when nothing matches

Use `first_match()` to try a spelling correction, a broader query or both. Each attempt keeps the original filters, facet selections and sort. For example, try a phrase first, then its correction, then the original words in any order:

```python
from python_sift import Match, Operator, Phrase
from python_sift.fallback import first_match

text = "lemon tatr"
search = RecipeIndex.search(Phrase(text))
chosen = first_match(
    search,
    {"all words": Match(text, operator=Operator.AND), "any word": Match(text)},
    spelling=True,
)
results = chosen.results
if chosen.strategy == "spelling":
    print(f"Showing results for {chosen.suggestion}")
```

Only an exact zero triggers the next attempt. `spelling=True` tries a correction when the backend offers one. Named queries run in insertion order, each replacing the original query, so give them their own field restrictions. `chosen.strategy` is `"original"` if the first search matched or nothing did, `"spelling"` for a correction, or the name you gave the winning query. Engine errors propagate.

Choose on page one without a snapshot. Use `chosen.search.page(2).execute()` or `chosen.search.after(results.next_cursor).execute()` to keep paging the same query. In async code, await `afirst_match()` from the same module.

## Turning phrases into filters

When visitors type "quiet apartments under 200", you can search for "quiet" and use the other words as filters. `QueryFilters` only recognizes phrases you declare. The same rules work on every backend.

```python
from python_sift.interpret import Bound, QueryFilters

rules = QueryFilters(
    {
        "apartments": PlaceIndex.kind == "apartment",
        "with wifi": PlaceIndex.amenities == "wifi",
        "under": Bound(PlaceIndex.price, "lt"),
        "at most": Bound(PlaceIndex.price, "lte"),
        "since": Bound(PlaceIndex.listed, "gte"),
    }
)

parsed = rules.parse("quiet apartments under 200")
parsed.text  # "quiet"
[item.phrase for item in parsed.matches]  # ["apartments", "under 200"]
search = parsed.apply(PlaceIndex.search())
```

`apply()` sets the remaining text and adds every extracted condition to the search's existing filters. If all the words became filters, or only punctuation is left, the search needs no text. Use `parsed.matches` to show visitors which filters you applied. Each item has the original `phrase` and its filter `condition`.

Matching goes from left to right, ignoring case and choosing the longest matching phrase at each position. Phrases consist of whitespace-separated tokens, so "red" won't match "redwood" or "red-hot". Quoted text and `-exclusions` stay text. A standalone `or` outside quotes leaves the entire query alone, since extracting one alternative could change its meaning.

`Bound` reads the next token as the field's number or date. Use `lt`, `lte`, `gt` or `gte` for less than, at most, greater than or at least. Invalid values such as "under many" stay text.

A rule must be a filter. `QueryFilters` raises `ConfigurationError` for text queries such as `Match` and for vector queries. Once the index's fields, translations and dimensions are configured, call `rules.validate(PlaceIndex)` or `PlaceParams.validate_extraction()` on your `SearchParams` subclass to check every phrase against the index without running a search. For Django search forms, `manage.py check` also checks each phrase against the configured backends.

For [search parameters](../reference/search-params.md), declare `q = Query(extract=rules)`. A Django search form takes `q = QueryField(extract=rules)`. Both keep the original input and apply the configured profile, prefix matching or syntax to the remaining text. If the input ends in a filter phrase, as in "quiet apartments", the visitor has finished typing "quiet", so it only matches as a whole word.

Spelling suggestions cover the whole input. For "qiet apartments under 200", `results.suggest()` gives "quiet apartments under 200", so a "did you mean" link keeps the filters. sift reads the corrected input with your rules before suggesting it. If a corrected word completes another filter phrase, sift runs one more search to check that the input still finds something. It suggests nothing if the corrected input would lose a filter. Replacing the query yourself, with `search.query("other text")`, makes suggestions correct only that text.

## Filtering

Filters narrow the results without changing their relevance. You write them as expressions on the index's fields:

```python
ArticleIndex.search().filter(ArticleIndex.section == "politics")
```

| Filter | Example |
|---|---|
| Equal, not equal | `ArticleIndex.section == "politics"`, `ArticleIndex.section != "sport"` |
| Compare | `ListingIndex.price <= 200`, `ArticleIndex.published_at >= last_month` |
| Range | `ListingIndex.price.range(100, 200)`, `ArticleIndex.published_at.range(start, None)` |
| One of | `ArticleIndex.section.any_of(["politics", "world"])` |
| Starts with | `ProductIndex.sku.startswith("AB-")` |
| Has a value | `ArticleIndex.author.exists()`, `~ArticleIndex.author.exists()` |
| Within a radius | `ListingIndex.location.within(sift.GeoPoint(52.37, 4.90), km=5)` |
| Within a box | `ListingIndex.location.within_box(top_left, bottom_right)` |
| Within a polygon | `ListingIndex.location.within_polygon([point_a, point_b, point_c])` |
| Document ids | `sift.DocumentIds(("12", "13"))` |

Ranges include both ends. `None` leaves an end open. `startswith()` is case-sensitive.

### Combining filters

Several arguments to `filter()` must all hold. Use `|` for "or", and `exclude()` to leave out what matches:

```python
ListingIndex.search().filter(ListingIndex.price <= 200, ListingIndex.bedrooms >= 2)
ListingIndex.search().filter(
    (ListingIndex.city == "Utrecht") | (ListingIndex.city == "Amsterdam")
)
ListingIndex.search().exclude(ListingIndex.kind == "room")
```

A filter on a list field matches when any element matches.

`!=` and `exclude()` also match documents where the field has no value. This is how search engines treat missing values.

Polygons take 3 to 100 corners. They can't cross the 180th meridian or contain a pole.

For filters on nested fields, see [Object and nested fields](nested-fields.md).

### Filters from field names

Sometimes field names are only known at runtime, for example when they come from configuration. You can then write filters as keyword lookups, with the same lookup names as Django:

```python
import python_sift as sift

ListingIndex.search().filter(city="Utrecht", price__lte=200)
ListingIndex.search().filter(sift.Q(city="Utrecht") | sift.Q(bedrooms__gte=3))
```

The lookups are `exact` (the default), `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull` and `startswith`. `sift.register_lookup(name)` adds your own.

Lookups are checked against the index. Still, don't build them from arbitrary request parameters. Use [search parameters](apis.md#declaring-parameters) instead, which only read the parameters you declare.

## Sorting

`order_by()` takes one or more sorts. Later sorts break ties in earlier ones.

```python
import python_sift as sift

ArticleIndex.search().order_by(ArticleIndex.published_at.desc())

# By section, then by relevance within a section
ArticleIndex.search("climate").order_by(ArticleIndex.section.asc(), sift.score.desc())

# Nearest first
ListingIndex.search().order_by(
    ListingIndex.location.by_distance(sift.GeoPoint(52.37, 4.90))
)
```

A search with text and no `order_by()` is ordered by relevance (`sift.score`). A search without text and without `order_by()` is in an order the backend chooses, which stays the same between requests.

Ties are broken by document id. Documents without a value for the sort field come last.

Sort fields must be declared `sortable`. Sorting by distance needs a geo field that is `filterable`.

## Pagination

### Page numbers

`page()` takes a page number, starting at 1, and an optional page size. The default size is 20.

```python
ArticleIndex.search("climate").page(3, size=50)
```

`results.page`, `results.page_size`, `results.num_pages`, `results.has_next` and `results.has_previous` describe the page.

Deep pages get slow, because the engine has to find and skip every earlier hit. Some engines refuse them. sift raises `UnsupportedFeature` before it sends such a request.

| Backend | Deepest result |
|---|---|
| Elasticsearch, OpenSearch | 10,000 (the index's `max_result_window`) |
| Meilisearch | 1,000 (the `max_total_hits` option) |
| Others | No limit |

Searches with [`boost()`](relevance.md#ranking-boosts) have a limit of their own on Meilisearch and Typesense. sift ranks every match there itself, so that each page comes from the same order. It does this for up to 10,000 matches, or the engine's smaller limit. A search with more matches, or with an inexact total, raises `UnsupportedFeature` on every page. Meilisearch's total is only exact below `max_total_hits`, so by default a boosted search there can have at most 999 matches. Narrow the search with filters, or sort by a field instead.

### Cursors

A cursor continues a search after the last hit of the previous page. Fetching a page by cursor costs the same at any depth, so use cursors for "load more" buttons, infinite scroll and exports.

```python
search = ArticleIndex.search().order_by(ArticleIndex.published_at.desc())
first = search.page(1, size=20).execute()
more = search.page(1, size=20).after(first.next_cursor).execute()
```

`results.next_cursor` is an opaque string. It is `None` after the last page.

A cursor only works with the sort it came from. Using it with another sort raises `InvalidCursor`.

A cursor holds the last hit's sort values in compressed form, in at most 32,768 characters. Sort values tens of kilobytes long don't fit. Reading `next_cursor` then raises `InvalidCursor`, and you need to page by number instead.

Cursors are signed, so a forged cursor is refused. Call `python_sift.query.cursor.set_secret(key)` at startup to set the signing key. django-sift sets it from `SECRET_KEY`. A `Cursor` parameter of [`SearchParams`](apis.md#parameters) refuses to work until a secret is set.

Cursors work on every backend. Typesense can't continue after a hit's sort values, and Meilisearch can't for a relevance order. There the cursor holds the hit's position instead, signed the same way, and sift fetches the pages that cover it. A cost of positions is that a document added or removed above that position between two pages shifts the next page by one. Meilisearch also stops at its `max_total_hits`, 1,000 by default.

A cursor continues from the index as it is now. Documents added or removed between two pages can appear or go missing. Use a snapshot if that matters.

### Snapshots

A snapshot keeps the results stable between pages, even if a document is added, changed or deleted:

```python
walk = search.snapshot(keep_alive=60)
first = walk.page(1, size=100).execute()
more = walk.page(1, size=100).after(first.next_cursor).execute()
```

The cursor holds the snapshot's ID, so later pages only need `after(cursor)`. Each page keeps the snapshot open for another `keep_alive` seconds, which can be 1 to 3600.

Hybrid searches page by number and refuse snapshots on every backend. Elasticsearch and OpenSearch open a point in time in the engine. Relaxed searches reuse it as words are dropped, and selected range facets count on the same snapshot as the hits.

Other built-in backends fetch the ordered hits on the first request and keep them in memory. This has a few limits:

- Later pages need the **same backend instance** and the same search. A different worker or a restart loses the snapshot. An expired or missing snapshot raises `InvalidCursor`.
- Each backend instance holds up to 32 open snapshots, each with up to 10,000 hits or the engine's smaller limit. Larger searches, inexact totals, `native()` hooks, hybrid searches and collapsed results raise `UnsupportedFeature`. Narrow the search or use plain cursors instead.
- When the engine limits the page size, the initial fetch can take several requests. Writes during that fetch may affect the snapshot.

Close a snapshot early with `backend.close_snapshot(results.spec.snapshot)`. Avoid opening one for every visitor.

### Every hit

`scan()` iterates over every match, which is useful for exports and batch jobs. It fetches up to `size` hits at a time (500 by default). For ordinary cursor searches it opens a snapshot automatically on Elasticsearch and OpenSearch, except with [`boost_proximity()`](relevance.md#words-close-together), which uses position cursors instead. Elsewhere, use `search.snapshot().scan()` to opt into storing the hits in memory:

```python
for hit in ArticleIndex.search().filter(ArticleIndex.section == "news").scan(size=500):
    export(hit.doc)
```

With `boost()` on Meilisearch and Typesense, every page of a scan ranks all matches again. Scan a snapshot there, which ranks them once.

Collapsed, nearest and hybrid searches use numbered pages, subject to the engine's result window. They keep track of returned IDs and raise `UnsupportedFeature` if a page repeats a hit. Scan a stable index: writes between pages can change the ranking.

In async code, use `async for hit in search.ascan()`. Scanning skips highlights and keeps facet selections in effect.

## Highlighting

`highlight()` marks where the text matched in the fields you name:

```python
ArticleIndex.search("climate").highlight(ArticleIndex.title, ArticleIndex.body)
```

`hit.highlights["title"]` is a tuple of HTML strings with the matches wrapped in `<mark>`. sift escapes the field's text first and adds the `<mark>` tags after that, so the strings are safe to render as HTML, for example with `|safe` in a template.

Only fields with a match appear in `hit.highlights`.

When the last word is matched as the start of a word (`prefix_last=True`, or `Autocomplete`), only the typed part of a word it starts is marked: "Lars <mark>Hen</mark>riksen" for "hen". See [Words that are still being typed](#words-that-are-still-being-typed).

### Snippets

For long text, pass `snippets` to get short fragments around the matches instead of the whole field:

```python
import python_sift as sift

ArticleIndex.search("climate").highlight(ArticleIndex.body, snippets=True)
ArticleIndex.search("climate").highlight(
    ArticleIndex.body, snippets=sift.Snippets(size=80, count=1)
)
```

Each fragment is about `size` characters long (150 by default). A field gets at most `count` fragments (3 by default). Fragments are cut at word boundaries, and `…` marks where text was left out.

## Reading results

```python
results.total  # the number of matches
results.total_is_exact  # False where the engine estimates the total
for hit in results:
    hit.id  # the document id
    hit.doc.title  # the document, typed as the index
    hit.score  # relevance, or None without text
    hit.highlights  # {"title": ("Climate <mark>policy</mark>",)}
results.facets[ArticleIndex.section].buckets
results.next_cursor
results.to_json(fields=["title", "section"])  # JSON-ready, with only these fields
results.raw  # the engine's own response
```

Scores can't be compared across backends, because each engine computes relevance its own way.

`results.objects()` loads the objects behind the hits, in hit order, through the index's `load_objects()`. In Django, see [Loading model instances](../django/model-indexes.md#loading-model-instances).

### Returning fewer fields

`only()` returns only some fields of each document. This is useful for list pages that don't need a long body:

```python
ArticleIndex.search("climate").only(ArticleIndex.title, ArticleIndex.published_at)
```

The other fields are `None` on the hits. Elasticsearch, OpenSearch, Meilisearch and Typesense return less data. Other backends trim the documents after the search.

## One hit per group

`collapse()` keeps the best hit for each value of a field. Use it to show one product per product family, or one article per story.

For several hits per group, group totals or a flat list that gives each group a turn, see [Grouping and diversifying results](result-groups.md).

```python
ProductIndex.search("shirt").collapse(ProductIndex.family)
```

The field must be facetable and hold a single value.

`total` then counts groups. Facets still count documents.

Documents without a value each form a group of their own. Elasticsearch and OpenSearch are the exception. They put all documents without a value in one group.

Collapsed results can be paged by number, not by cursor.

On Elasticsearch, OpenSearch and Typesense the number of groups can be approximate, and `total_is_exact` is `False`. `scan()` continues until a short page rather than stopping at that estimate.

## More like this

`similar_to()` finds documents whose text is like that of the documents you give. The given documents are left out of the results.

```python
ArticleIndex.search().similar_to("42")
ArticleIndex.search().similar_to("42", "57", fields=[ArticleIndex.body], terms=20)
```

You can combine it with filters and facets like any other search.

Elasticsearch and OpenSearch run their own `more_like_this` query. Other backends read the given documents and take their `terms` most frequent words (12 by default). sift skips stopwords and words shorter than three letters. It then searches for those words. On Meilisearch, more than ten terms require separate word searches under the same limits as a long `Match`.

To find documents that are close in meaning rather than documents that share words, use [vectors](vectors.md).

## Choosing a backend for one search

A search runs on the first backend in the index's `Meta.backends`. `using()` runs it on another backend the index is stored on:

```python
ArticleIndex.search("climate").using("postgres")
```

See [One index on several backends](multiple-indexes.md#one-index-on-several-backends).

## When a backend can't do something

Each backend declares which features it supports. If a search needs a feature its backend lacks, sift raises `sift.UnsupportedFeature` before anything is sent. The error message says what's missing.

If the engine refuses a request, sift raises `sift.BackendError` with the engine's message.

See [Features per backend](../reference/backends/index.md) and [Exceptions](../reference/exceptions.md).

## Sync and async

Every method that talks to a backend has an async version:

| Sync | Async |
|---|---|
| `search.execute()` | `await search.aexecute()` |
| `search.suggest(text)`, `results.suggest()` | `await search.asuggest(text)`, `await results.asuggest()` |
| `search.facet_values(field, text)` | `await search.afacet_values(field, text)` |
| `for hit in search.scan()` | `async for hit in search.ascan()` |
| `results.objects()` | `await results.aobjects()` |

Elasticsearch, OpenSearch, Typesense, Solr and Meilisearch use async HTTP clients.

The PostgreSQL backend uses an async database engine when you set its `async_url` option. Without it, and on SQLite and the memory backend, async searches run in a worker thread.

## See also

- [Facets](facets.md)
- [Autocomplete and suggestions](autocomplete.md)
- [Relevance](relevance.md)
- [Search API reference](../reference/search-api.md)
