# Searching

```python
import sift  # with Django: import django_sift as sift

results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.category == "news", ArticleIndex.published_at >= last_month)
    .exclude(ArticleIndex.topics.any_of(["opinion", "sponsored"]))
    .facet(ArticleIndex.category.terms(multi=True).select("news"))
    .order_by(sift.score.desc(), ArticleIndex.published_at.desc())
    .highlight(ArticleIndex.title)
    .page(2, size=20)
    .execute()
)
```

A search is immutable: every method returns a new search, and nothing runs until `.execute()` or `await .aexecute()`. That makes it easy to build a base search once and vary it.

- [Text](#text)
- [Filters](#filters)
- [Facets](#facets)
- [Sorting](#sorting)
- [Ranking boosts](#ranking-boosts)
- [Highlighting and snippets](#highlighting-and-snippets)
- [Paging and cursors](#paging-and-cursors)
- [One hit per group](#one-hit-per-group)
- [More like this](#more-like-this)
- ["Did you mean"](#did-you-mean)
- [Results](#results)
- [Several indexes at once](#several-indexes-at-once)
- [Choosing a backend per search](#choosing-a-backend-per-search)
- [Sync and async](#sync-and-async)

When a backend can't do something a search asks for, the search raises `UnsupportedFeature` before anything is sent. When the engine refuses a request or fails to carry it out (a bad native query, a rejected document), sift raises `BackendError` with what the engine reported; both come from `sift.exceptions`. The table in [Backends](backends/README.md#what-each-backend-supports) shows what's supported where.

## Text

```python
ArticleIndex.search("climate")  # any of the words, in all searchable fields
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(3), ArticleIndex.body]
)
ArticleIndex.search(
    sift.Match("climate policy", operator=sift.Operator.AND)
)  # all words
ArticleIndex.search(sift.Phrase("climate policy"))  # the exact phrase
ArticleIndex.search(sift.Fuzzy("climte"))  # tolerates typos
ArticleIndex.search(sift.Autocomplete("climate pol"))  # search as you type
ArticleIndex.search(sift.Phrase("climate policy") | sift.Fuzzy("klimate"))
```

| Query | Matches | Notes |
|---|---|---|
| plain text / `Match` | any of the words (`Operator.OR`, the default), or all of them (`Operator.AND`) | Ranked by relevance |
| `Phrase` | the words next to each other, in order | |
| `Fuzzy` | words within a small edit distance | Always on in Meilisearch and Typesense. PostgreSQL needs `fuzzy: True`; SQLite has none. |
| `Autocomplete` | every word, the last one as a prefix: `"climate pol"` finds "Climate policy" | Uses the fields declared `TextField(autocomplete=True)`, or all searchable ones |

**Search box syntax.** `sift.UserQuery` reads what people type into a search box:

```python
ArticleIndex.search(sift.UserQuery('climate "carbon tax" -opinion'))
ArticleIndex.search(
    sift.UserQuery("cottage or cabin forest")
)  # (cottage OR cabin) AND forest
```

| Typed | Means |
|---|---|
| `climate policy` | both words |
| `"carbon tax"` | the phrase |
| `-opinion`, `-"press release"` | not this word or phrase |
| `cabin or cottage` | either |

- **Robust:** anything else is taken as plain words, so no input can break a search.
- **Meilisearch and Typesense** read quotes and `-` themselves. `or` can't be expressed there, so a query containing it matches any of the words instead.
- **Other backends:** sift turns the syntax into `Match`/`Phrase` queries, so synonyms, stopwords and highlighting work as usual.
- **In search parameters and forms:** `sift.params.Text(syntax=True)` and Django's `QueryField(syntax=True)` use it for a search box.

- **Fields and boosts.** Without `fields=`, every searchable field is used with its declared `boost`. With `fields=`, only those, with the boosts given there.
- **Combining.** Text queries combine with `&`, `|` and `~`. Meilisearch and Typesense take one query string per search, so they refuse combinations.
- **How relevance is computed** depends on the engine: BM25 in Elasticsearch, OpenSearch and SQLite, `ts_rank` in PostgreSQL, ranking rules in Meilisearch, and Typesense's text match score. Each [backend page](backends/README.md) explains what sift uses and what you can change. Scores aren't comparable across backends.

### Search profiles: what each kind of search reads

One value can be searched several ways: a product title as words for the search page, as you type for suggestions, exactly for codes. A **profile** says what one kind of search reads: which fields (or [variants](indexes.md) of them), how much a match in each counts, and how each matches.

```python
class ProductIndex(sift.Index):
    title = sift.TextField(searchable=True)
    title_typed = sift.TextField(variant_of="title", searchable=True)
    sku = sift.TextField(searchable=True)

    main = sift.Profile(
        sift.Searched(title, boost=3),
        sift.Searched(title_typed, match=sift.Matching.PREFIX),
        sku,
        label="Search page",
    )
    codes = sift.Profile(sift.Searched(sku, match=sift.Matching.PHRASE))


ProductIndex.search("copper ket")  # reads "main"
ProductIndex.search().query("AB-123", profile="codes")
```

- **`main`** is what plain text searches read; **`autocomplete`** is what `Autocomplete` reads. An index without its own gets them from its fields (searchable ones with their boosts; `autocomplete=True` ones).
- **Matching:** `WORDS` (any order, the default), `PREFIX` (as you type), `FUZZY` (despite typos), `PHRASE` (together, in order). A profile mixing them searches each way and adds the scores up. Meilisearch and Typesense take one query per search, so there it becomes one query over all the profile's fields: Typesense matches each field as a prefix or not as the profile says; Meilisearch, which always tolerates typos, matches the last word as a prefix in all of them when any is matched as you type. Phrase entries are read as words on both.
- **Search boxes** read `main`; `QueryField(profile="codes")` (or `params.Text(profile=...)`) picks another.
- **In Django's admin,** each index's **Relevance** section edits profiles (a profile set there replaces the code's of the same name, or adds one) with results compared before and after, and a search page's builder picks which one its search box reads.

## Filters

Filters are expressions on the index's fields. They never affect relevance.

```python
.filter(ArticleIndex.category == "news")
.filter(ArticleIndex.rating >= 4.5, ArticleIndex.views < 1000)  # several = AND
.filter((ArticleIndex.category == "news") | (ArticleIndex.rating > 4))
.filter(~ArticleIndex.author_name.exists())  # missing values
.filter(ArticleIndex.published_at.range(start, end))  # inclusive; None = open-ended
.filter(ArticleIndex.category.any_of(["news", "blog"]))
.filter(ArticleIndex.category.startswith("tech-"))  # case-sensitive
.filter(ArticleIndex.location.within(sift.GeoPoint(52.37, 4.90), km=5))
.filter(ArticleIndex.location.within_box(sift.GeoPoint(52.5, 4.7), sift.GeoPoint(52.2, 5.1)))
.filter(ArticleIndex.location.within_polygon([sift.GeoPoint(52.6, 4.7), sift.GeoPoint(52.6, 5.3), sift.GeoPoint(52.0, 5.3)]))
.filter(sift.DocumentIds(("12", "13")))
.exclude(ArticleIndex.category == "draft")
```

- **List fields** match when any element matches.
- **Polygons** take 3 to 100 corners in order, in either direction; a closing corner equal to the first is fine. They can't cross the 180th meridian or contain a pole. Native on Elasticsearch and OpenSearch (`geo_shape`), Meilisearch (`_geoPolygon`) and Typesense; computed in SQL (ray casting, no PostGIS needed) on PostgreSQL and SQLite.
- **Object and nested fields** are filtered by their sub-fields: `ProductIndex.author.country == "nl"`. For several conditions on one element of a nested field, use [`match()`](indexes.md#object-and-nested-fields).
- **`!=` and `exclude()`** also match documents where the field is missing, as search engines do.

**Keyword lookups.** For field names that only arrive at runtime (forms, URL parameters, admin configuration), the same filters can be written as lookups, with Django's lookup names. They're validated against the index:

```python
.filter(category="news", rating__gte=4.5)
.filter(sift.Q(category="news") | sift.Q(rating__gt=4))
```

The lookups are `exact` (the default), `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull` and `startswith`, and `sift.register_lookup(name)` adds your own. Don't build lookups from arbitrary request keys; [search parameters](search-params.md) read only what you declare.

## Facets

Facets count values over the matching documents, e.g. for a filter sidebar.

```python
.facet(ArticleIndex.category.terms(size=20))  # value counts
.facet(ArticleIndex.category.terms(multi=True).select("news", "blog"))
.facet(ArticleIndex.views.histogram(interval=1000))
.facet(ArticleIndex.published_at.histogram(interval=sift.CalendarInterval.WEEK))
.facet(ArticleIndex.price.ranges([(None, 50), (50, 100), (100, None)]))
.facet(ArticleIndex.price.ranges([(None, 50), (50, None)], stats=True))  # plus min/max
.facet(ArticleIndex.price.ranges([(None, 50), (50, 100)], multi=True).select((None, 50)))
.facet(ArticleIndex.price.stats())  # min and max, e.g. for a slider
```

| Facet | Result |
|---|---|
| `terms(size=10)` | the `size` most common values with counts, most common first |
| `terms(multi=True).select(...)` | **multi-select**: the selection narrows the hits and the *other* facets, but not this facet's own counts, so users can tick several values |
| `terms().select(...)` | single-select: the selection narrows everything, its own counts included |
| `histogram(interval=)` | counts per bucket: a number width, or a `CalendarInterval` (day, week starting Monday, month, year) for dates. Empty buckets are left out. |
| `ranges([...])` | counts per `(lower, upper)` range: lower inclusive, upper exclusive, `None` open-ended. A bucket's `value` is its pair. |
| `ranges([...], multi=True).select(...)` | picked ranges, like a multi-select terms facet: hits fall in any of them, and this facet keeps counting its other ranges. Works on every backend: while a multi-select range is picked, its own counts take one extra count-only query |
| `stats()` | `FacetResult.stats`: `Stats(min, max)` over the matching documents |

```python
for bucket in results.facets[ArticleIndex.category].buckets:
    bucket.value, bucket.count, bucket.selected
results.facets[ArticleIndex.price].stats  # Stats(min=..., max=...)
```

A search holds one facet per field; a later `.facet()` on the same field replaces the earlier one. On Meilisearch and Typesense, multi-select facets, histograms, ranges and stats are emulated with extra queries, sent with the search in one request; histogram buckets take a second one, once the field's bounds are known.

### Searching within a facet's values

When a facet has too many values to list (brands, tags, authors), give it a search box:

```python
search = ProductIndex.search("running shoes").facet(
    ProductIndex.brand.terms(multi=True)
)
search.facet_values(
    ProductIndex.brand, "ad"
)  # [Bucket("Adidas", 31), Bucket("New Balance Advanced", 4)]
await search.afacet_values(ProductIndex.brand, "ad", size=5)
```

- **What matches:** values with a word starting with the typed text, ignoring case: `"bal"` finds `"New Balance"`. Values are matched as indexed, so index the text people see (a brand's name rather than its id).
- **What's counted:** the search's matches, its text and filters included, most common first. Like a multi-select facet, the field's own selection is ignored, so every value stays pickable; selections on other facets narrow it.
- **Cost:** one request. It's native on Elasticsearch, OpenSearch, Meilisearch (facet search) and Typesense (`facet_query`) for text and keyword fields. Elsewhere, and for other field types, sift looks through the field's 1,000 most common values among the matches, so it's exact unless the field has more distinct values than that among the matches.
- `size` defaults to 10 and is capped at 100. The typed text is cut at 100 characters; blank text returns no values.

Django has a [ready-made JSON view](django/forms-and-views.md#searching-facet-values) for it.

## Sorting

```python
.order_by(ArticleIndex.published_at.desc())
.order_by(ArticleIndex.category.asc(), sift.score.desc())  # relevance as a tiebreak
.order_by(ArticleIndex.location.by_distance(sift.GeoPoint(52.37, 4.90)))  # nearest first
```

- **Default order.** With text and no `order_by()`, results are ordered by relevance. Without text, the order is backend-defined but stable.
- **Ties.** Ties are broken by document id, so the order is always total.
- **Missing values** sort last.
- Sort fields must be declared `sortable`.

## Ranking boosts

Boosts let a number (popularity, sales, rating) or a date (recency) lift the relevance score:

```python
.query("tent").boost(ProductIndex.sales)  # score × (1 + ln(1 + sales))
.query("news").boost(ArticleIndex.published_at, half_life=timedelta(days=30))
.boost(ProductIndex.sales, weight=0.5)  # no text: boosts alone order the results
```

- **Numbers:** the score is multiplied by `1 + weight × ln(1 + value)`, so the lift grows ever more slowly.
- **Dates:** by `1 + weight × 0.5^(age / half_life)`, so the lift halves every `half_life`.
- **Several boosts** add up. Documents without a value aren't lifted.

Boost fields must be `filterable` or `sortable`.

Backends: Elasticsearch and OpenSearch use `function_score`, and PostgreSQL, SQLite and memory compute the same formula. Meilisearch and Typesense have no per-query numeric scoring, so boosts raise `UnsupportedFeature` there; their backend pages describe their native ranking settings instead.

## Highlighting and snippets

```python
.highlight(ArticleIndex.title, ArticleIndex.body)  # whole fields, matches in <mark>
.highlight(ArticleIndex.body, snippets=True)  # fragments around the matches
.highlight(ArticleIndex.body, snippets=sift.Snippets(size=80, count=1))
```

`hit.highlights["title"]` is a tuple of **safe HTML** strings: the text is HTML-escaped first, and only then are `<mark>` tags added, whatever the indexed text contains.

- **Snippets** are about `size` characters (default 150), at most `count` per field (default 3). They're cut at word boundaries, with `…` where text was left out.
- **Same on every engine:** sift cuts snippets itself from the engine's highlighted text.
- **Which fields:** only fields with a match appear.

## Paging and cursors

```python
.page(3, size=50)  # pages start at 1
```

**Page numbers have a depth limit.** The engine has to find and skip every earlier hit, so deep pages get slow. Elasticsearch and OpenSearch refuse anything past 10,000 hits, and Meilisearch past `max_total_hits` (1,000 by default). sift raises `UnsupportedFeature` before sending such a request.

**Cursors** (keyset pagination) cost the same at any depth. Use them for "load more", infinite scroll or exports:

```python
first = search.order_by(ArticleIndex.published_at.desc()).page(1, size=20).execute()
more = (
    search.order_by(ArticleIndex.published_at.desc())
    .page(1, size=20)
    .after(first.next_cursor)
    .execute()
)
```

- **The cursor itself.** `next_cursor` is an opaque string, `None` after the last page. A cursor only works with the sort it came from; any other sort raises `InvalidCursor`. It holds the last hit's sort values, compressed, in at most 32,768 characters; if they don't fit (sort values tens of kilobytes long), `next_cursor` raises `InvalidCursor`: page by number instead.
- **Forged cursors.** django-sift signs cursors with your `SECRET_KEY`, so forged ones are refused. Without Django, call `sift.query.cursor.set_secret(...)`.
- **Backends.** Supported everywhere except Typesense. Meilisearch can't continue a relevance order, so its cursors need an `order_by()` on fields.
- **Writes during a walk.** A cursor continues after the last hit as the index is *now*: documents added, changed or removed meanwhile can appear, move or vanish between pages. For a consistent walk, use a snapshot.

**Snapshots** page over the index as it was when the first page ran (a point in time, on Elasticsearch and OpenSearch):

```python
walk = search.order_by(ArticleIndex.published_at.desc()).snapshot(keep_alive=60)
first = walk.page(1, size=100).execute()
more = walk.page(1, size=100).after(first.next_cursor).execute()  # same snapshot
```

- **The snapshot travels in the cursor** (signed like the rest), so later pages need only `after(cursor)`, e.g. from a `?cursor=` parameter.
- **Lifetime.** Each page keeps it open another `keep_alive` seconds (1 to 3600). Once it expires, its cursors raise `InvalidCursor`. `backend.close_snapshot(results.spec.snapshot)` releases it early.
- **Cost.** A snapshot holds index segments on the engine, which has a limit on how many are open. Don't open one per visitor without rate limiting.
- **Other backends** raise `UnsupportedFeature`; plain cursors are the closest they have.

**Every hit**, for exports and batch jobs: `scan()` pages through all matches with cursors, over a snapshot where the backend has one, and closes it at the end:

```python
for hit in ArticleIndex.search().filter(ArticleIndex.category == "news").scan(size=500):
    export(hit.doc)

async for hit in search.ascan(size=500):
    ...
```

It leaves facets and highlights out, and works where cursors do. Without a sort it walks in the backend's own order.

## One hit per group

```python
ProductIndex.search("shirt").collapse(ProductIndex.family)
```

Keeps the best hit per value of a field, in the search's own order: one product per family, one article per story.

- **Counting.** `total` counts groups; facets still count documents.
- **Missing values.** Documents without a value are groups of their own. Elasticsearch and OpenSearch are the exception: they put them together in one group.
- **Which field.** It must be facetable and single-valued.
- **Paging.** Collapsed results page by number, not with cursors.

On Elasticsearch and OpenSearch, `total` comes from a cardinality aggregation: it's approximate on large sets, and `total_is_exact` is `False`.

## More like this

```python
ArticleIndex.search().similar_to("42")  # articles like article 42
ArticleIndex.search().similar_to("42", "57", fields=[ArticleIndex.body], terms=20)
ArticleIndex.search().similar_to("42").filter(ArticleIndex.category == "news")
```

Finds documents with text like the given documents' text, and leaves out the given documents themselves. Combine it with filters, facets and paging as usual.

- **Elasticsearch and OpenSearch** run their native `more_like_this` query, which picks the most telling words of the documents. It can't read autocomplete (`search_as_you_type`) fields, so those are left out.
- **Every other backend** emulates it. sift reads the documents, takes their `terms` most frequent words (three letters or more, without common words and your stopwords), and searches for those.
- **With vectors**, `ArticleIndex.embedding.nearest(article_vector)` finds documents close in meaning rather than in words.

## "Did you mean"

```python
results = ArticleIndex.search("cotage by the sea").execute()
if not results.total:
    suggestion = results.suggest()
    # Suggestion(text="cottage by the sea", corrections={"cotage": "cottage"})

ArticleIndex.search().suggest("cotage")  # directly, without searching first
```

Each word that isn't in the index becomes the closest indexed word:
- at most 1 edit for words up to 4 letters, 2 for longer ones;
- ties go to the word found in most documents;
- indexed words stay as typed.

`None` means nothing needs correcting, or nothing is close enough. A suggestion is one extra request, so ask for one when a search found little. [Search parameters](search-params.md) and the Django views add it by themselves when nothing is found.

Where the candidate words come from:

| Backend | Candidates |
|---|---|
| Elasticsearch, OpenSearch | the term suggester |
| Meilisearch, Typesense | a typo-tolerant search for each word, reading which words matched |
| SQLite | FTS5's vocabulary table; only words with the same first letter |
| PostgreSQL | trigram similarity; needs `fuzzy: True`. It reads the index's documents, so keep it for searches that found little. |
| Memory | the documents |

## Results

```python
results.total  # number of matches (groups, when collapsed)
results.total_is_exact  # False where an engine only estimates
results.page, results.page_size, results.num_pages, results.has_next

for hit in results:  # Hit[ArticleIndex]
    hit.id  # the document id (the primary key for model indexes)
    hit.doc.title  # typed: str
    hit.doc.rating  # typed: float | None
    hit.score  # relevance, or None without text; scales differ per backend
    hit.highlights  # {"title": ("Climate <mark>policy</mark>",)}

results.facets[ArticleIndex.category].buckets
results.objects()  # model indexes: the model instances, in hit order
results.next_cursor  # for cursor paging
results.suggest()  # "did you mean"
results.to_json(fields=["title"])  # JSON-ready; name the fields to publish
results.raw  # the backend's native response
```

Results are plain data and can be pickled, which is how the result cache stores them.

**Fewer fields.** `only()` returns just some fields of each document, e.g. a list page that doesn't need the long `body`:

```python
ArticleIndex.search("climate").only(ArticleIndex.title, ArticleIndex.published_at)
ProductIndex.search().only(ProductIndex.author.name, ProductIndex.variants)
```

The other fields are `None` on the hits. Highlights, sorting, cursors and facets are unaffected. Elasticsearch, OpenSearch (`_source`), Meilisearch (`attributesToRetrieve`) and Typesense (`include_fields`) send less; other backends trim the documents after the search. A nested field's sub-field brings its whole elements. Django's `SearchJsonView` and `AutocompleteView` fetch only the fields they publish.

## Several indexes at once

A site-wide search box often searches articles, products and pages together. `MultiSearch` runs several searches and merges their hits into one ranked list:

```python
results = (
    sift.MultiSearch(
        (
            ArticleIndex.search("climate"),
            ProductIndex.search("climate").filter(ProductIndex.in_stock == True),
        ),
        weights=(1, 0.5),  # optional: favour articles
    )
    .page(1, size=20)
    .execute()
)

for hit in results:  # MultiHit
    hit.index, hit.id, hit.doc, hit.highlights, hit.score
results.total  # the searches' totals added up
results.parts[1].facets[ProductIndex.brand]  # each search keeps its own facets
results.to_json({"blog.article": ["title"], "shop.product": ["name", "price"]})
```

- **How hits are merged.** Scores from different indexes, and different engines, aren't comparable, so hits are merged by **reciprocal rank fusion**. A hit at position `r` of a search scores `weight / (60 + r)`, so each search's best hits come first and alternate.
- **Each search runs as usual:** its own backend, filters, facets, highlighting and sorting. Searches can be on different backends.
- **Paging.** To fill page `n`, each search fetches its first `n × size` hits, so deep pages cost more. Pages stop at the first 1,000 hits, and cursors aren't supported (both raise `InvalidSearch`).
- **Async.** `await multi.aexecute()` runs the searches concurrently.
- **Per-user scoping** applies per search: build each from the search your view scoped for the user.

## Choosing a backend per search

An index's searches run on the first alias in `Meta.backends`. `.using("alias")` picks another backend the index lives on, e.g. a PostgreSQL backend for the admin and Elasticsearch for the site.

## Sync and async

Everything that touches a backend has an async counterpart:

| Sync | Async |
|---|---|
| `search.execute()` | `await search.aexecute()` |
| `search.suggest(text)`, `results.suggest()` | `await search.asuggest(text)`, `await results.asuggest()` |
| `search.facet_values(field, text)` | `await search.afacet_values(field, text)` |
| `for hit in search.scan()` | `async for hit in search.ascan()` |
| `results.objects()` | `await results.aobjects()`; model indexes use Django's async ORM |
| `SearchView`, `SearchJsonView`, `AutocompleteView` | `AsyncSearchView`, `AsyncSearchJsonView`, `AsyncAutocompleteView` |

How each backend runs async searches:
- **Elasticsearch, OpenSearch, Typesense and Solr:** their native async clients, one per event loop (clients can't be shared between loops, e.g. across `asyncio.run()` calls), follow-up requests (histograms, pins) included.
- **Meilisearch:** its HTTP API over `httpx.AsyncClient`, one per event loop, as its client is synchronous; facet value search and suggestions run that client in a worker thread.
- **Django's PostgreSQL and SQLite backends:** through `sync_to_async`, on the thread Django uses for database access.
- **PostgreSQL without Django:** on an async engine when `OPTIONS["async_url"]` or `async_engine` is set (tested with psycopg), otherwise in a worker thread. SQLite without Django runs in a worker thread: its SQL functions are registered on sync connections.
- **Everything else** (memory): in a worker thread.

Rewriters (synonyms, curations, your own) may read a database, so an async search runs them off the event loop: in a worker thread, or with django-sift through `sync_to_async`, like any ORM call from async code. Another framework sets `sift.query.rewrite.run_blocking` to its own.

Indexing is synchronous. It runs after commit, in a task, or from a command, so it doesn't block requests. DRF views are synchronous, so `SearchAPIView` is too.
