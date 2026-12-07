---
title: Searching
description: Text queries, filters, sorting, pagination, highlighting and results.
---

A search starts from the index and runs when you call `.execute()`:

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

A search is immutable. Every method returns a new search, so you can build a base search once and vary it:

```python
published = ArticleIndex.search().filter(ArticleIndex.status == "published")
latest = published.order_by(ArticleIndex.published_at.desc())
about_climate = published.query("climate")
```

In async code, use `await search.aexecute()`.

## Text

```python
ArticleIndex.search("climate")  # any of the words, in every searchable field
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(3), ArticleIndex.body]
)
ArticleIndex.search(sift.Match("climate policy", operator=sift.Operator.AND))
ArticleIndex.search(sift.Phrase("climate policy"))
ArticleIndex.search(sift.Fuzzy("climte"))
ArticleIndex.search(sift.Autocomplete("climate pol"))
```

| Query | Matches |
|---|---|
| plain text, `Match` | Any of the words (`Operator.OR`, the default), or all of them (`Operator.AND`) |
| `Phrase` | The words next to each other, in order |
| `Fuzzy` | Words within a small number of typos |
| `Autocomplete` | Every word, the last one as a prefix: "climate pol" finds "Climate policy". See [Autocomplete](autocomplete.md). |

Without `fields=`, text is matched in every searchable field with its declared `boost`. With `fields=`, only in those fields, with the boosts you give.

Text queries combine with `&`, `|` and `~`: `sift.Phrase("climate policy") | sift.Fuzzy("klimate")`. Meilisearch and Typesense take one query string per search, so they refuse combinations.

Typo tolerance differs per engine. Meilisearch and Typesense tolerate typos in every query. PostgreSQL needs the `fuzzy` option. SQLite and memory have none.

### Search box syntax

`sift.UserQuery` reads what people type into a search box:

```python
ArticleIndex.search(sift.UserQuery('climate "carbon tax" -opinion'))
```

| Typed | Means |
|---|---|
| `climate policy` | Both words |
| `"carbon tax"` | The phrase |
| `-opinion`, `-"press release"` | Not this word or phrase |
| `cabin or cottage` | Either word |

Anything else is read as plain words, so no input can break a search. Meilisearch and Typesense read quotes and `-` themselves, but can't express `or`; there a query with `or` matches any of the words. In forms, `QueryField(syntax=True)` and `python_sift.params.Query(syntax=True)` turn it on.

## Filters

Filters narrow the results without changing their relevance. Write them as expressions on the index's fields:

```python
ArticleIndex.search().filter(ArticleIndex.section == "politics")
```

| Filter | Example |
|---|---|
| Equal, not equal | `ArticleIndex.section == "politics"`, `ArticleIndex.section != "sport"` |
| Compare | `ListingIndex.price <= 200`, `ArticleIndex.published_at >= last_month` |
| Range, inclusive; `None` is open | `ListingIndex.price.range(100, 200)`, `ArticleIndex.published_at.range(start, None)` |
| One of | `ArticleIndex.section.any_of(["politics", "world"])` |
| Starts with (case-sensitive) | `ProductIndex.sku.startswith("AB-")` |
| Has a value | `ArticleIndex.author.exists()`, `~ArticleIndex.author.exists()` |
| Within a radius | `ListingIndex.location.within(sift.GeoPoint(52.37, 4.90), km=5)` |
| Within a box | `ListingIndex.location.within_box(top_left, bottom_right)` |
| Within a polygon | `ListingIndex.location.within_polygon([point_a, point_b, point_c])` |
| Document ids | `sift.DocumentIds(("12", "13"))` |

Combine them:

```python
ListingIndex.search().filter(
    ListingIndex.price <= 200, ListingIndex.bedrooms >= 2
)  # several arguments: all must hold
ListingIndex.search().filter(
    (ListingIndex.city == "Utrecht") | (ListingIndex.city == "Amsterdam")
)
ListingIndex.search().exclude(ListingIndex.kind == "room")
```

- A filter on a list field matches when any element matches.
- `!=` and `exclude()` also match documents where the field is missing, as search engines do.
- Polygons take 3 to 100 corners. They can't cross the 180th meridian or contain a pole.
- For nested fields, see [Object and nested fields](nested-fields.md).

### Filters from field names

When field names only arrive at runtime (configuration, an admin setting), write filters as keyword lookups, with Django's lookup names:

```python
ListingIndex.search().filter(city="Utrecht", price__lte=200)
ListingIndex.search().filter(sift.Q(city="Utrecht") | sift.Q(bedrooms__gte=3))
```

The lookups are `exact` (the default), `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull` and `startswith`. `sift.register_lookup(name)` adds your own. Lookups are checked against the index, but don't build them from arbitrary request keys: use [search parameters](apis.md#any-framework-searchparams), which read only what you declare.

## Sorting

```python
ArticleIndex.search().order_by(ArticleIndex.published_at.desc())
ArticleIndex.search("climate").order_by(
    ArticleIndex.section.asc(), sift.score.desc()
)  # relevance as a tiebreak
ListingIndex.search().order_by(
    ListingIndex.location.by_distance(sift.GeoPoint(52.37, 4.90))
)  # nearest first
```

- With text and no `order_by()`, results are ordered by relevance (`sift.score`).
- Without text and without `order_by()`, the order is up to the backend, but stable.
- Ties are broken by document id.
- Documents without a value sort last.
- Sort fields must be `sortable`. Distance sorting needs a `filterable` geo field.

## Pagination

### Page numbers

```python
ArticleIndex.search("climate").page(3, size=50)  # pages start at 1
```

`results.page`, `results.page_size`, `results.num_pages` and `results.has_next` describe the page.

Deep pages get slow, because the engine finds and skips every earlier hit. Some engines refuse them. sift raises `UnsupportedFeature` before sending such a request:

| Backend | Deepest result |
|---|---|
| Elasticsearch, OpenSearch | 10,000 (`max_result_window`) |
| Meilisearch | 1,000 (the `max_total_hits` option) |
| Others | No limit |

### Cursors

Cursors cost the same at any depth. Use them for "load more", infinite scroll and exports:

```python
search = ArticleIndex.search().order_by(ArticleIndex.published_at.desc())
first = search.page(1, size=20).execute()
more = search.page(1, size=20).after(first.next_cursor).execute()
```

- `next_cursor` is an opaque string, `None` after the last page.
- A cursor only works with the sort it came from. Another sort raises `InvalidCursor`.
- A cursor holds the last hit's sort values, compressed, in at most 32,768 characters. If they don't fit (sort values tens of kilobytes long), `next_cursor` raises `InvalidCursor`: page by number instead.
- django-sift signs cursors with your `SECRET_KEY`, so forged ones are refused. Without Django, call `python_sift.query.cursor.set_secret(key)` at startup.
- Cursors work everywhere except Typesense. Meilisearch can't continue a relevance order, so there a cursor search needs an `order_by()` on fields.
- A cursor continues from the index as it is now. Documents added or removed in the meantime can appear or vanish between pages.

### Snapshots

On Elasticsearch and OpenSearch, a snapshot pages over the index as it was when the first page ran:

```python
walk = search.snapshot(keep_alive=60)
first = walk.page(1, size=100).execute()
more = walk.page(1, size=100).after(first.next_cursor).execute()
```

The snapshot travels in the cursor, so later pages only need `after(cursor)`. Each page keeps it open another `keep_alive` seconds (1 to 3600). Engines limit how many snapshots are open at once, so don't open one per visitor. Other backends raise `UnsupportedFeature`.

### Every hit

`scan()` walks through all matches for exports and batch jobs. It pages with cursors, over a snapshot where the backend has one:

```python
for hit in ArticleIndex.search().filter(ArticleIndex.section == "news").scan(size=500):
    export(hit.doc)
```

`async for hit in search.ascan()` is the async version. It leaves out facets and highlights, and works wherever cursors do.

## Highlighting

```python
ArticleIndex.search("climate").highlight(ArticleIndex.title, ArticleIndex.body)
ArticleIndex.search("climate").highlight(ArticleIndex.body, snippets=True)
ArticleIndex.search("climate").highlight(
    ArticleIndex.body, snippets=sift.Snippets(size=80, count=1)
)
```

`hit.highlights["title"]` is a tuple of safe HTML strings, with matches in `<mark>`. The text is HTML-escaped first, and only then are the `<mark>` tags added, so it's safe to render with `|safe`.

With `snippets`, long text is cut to fragments around the matches: about `size` characters each (150), at most `count` per field (3), cut at word boundaries with `…`. Only fields with a match appear in `hit.highlights`.

## Results

```python
results.total  # number of matches
results.total_is_exact  # False where the engine estimates
for hit in results:
    hit.id  # the document id (the primary key for model indexes)
    hit.doc.title  # typed: str
    hit.score  # relevance, or None without text
    hit.highlights  # {"title": ("Climate <mark>policy</mark>",)}
results.facets[ArticleIndex.section].buckets
results.objects()  # model indexes: the instances, in hit order
results.next_cursor
results.to_json(fields=["title", "section"])  # JSON-ready, only these fields
results.raw  # the engine's own response
```

Scores aren't comparable across backends. Each engine computes relevance its own way.

`results.objects()` loads the model instances in one query through `get_queryset()`, skipping objects deleted since they were indexed. `await results.aobjects()` uses Django's async ORM.

### Fewer fields

`only()` returns some fields of each document, for example a list page that doesn't need the long body:

```python
ArticleIndex.search("climate").only(ArticleIndex.title, ArticleIndex.published_at)
```

The other fields are `None` on the hits. Elasticsearch, OpenSearch, Meilisearch and Typesense are asked for less; other backends trim documents after the search.

## One hit per group

```python
ProductIndex.search("shirt").collapse(ProductIndex.family)
```

`collapse()` keeps the best hit per value of a field: one product per family, one article per story.

- `total` counts groups. Facets still count documents.
- The field must be facetable and single-valued.
- Documents without a value are groups of their own, except on Elasticsearch and OpenSearch, which put them in one group.
- Collapsed results page by number, not by cursor.
- On Elasticsearch and OpenSearch the group count is approximate on large sets, and `total_is_exact` is `False`.

## More like this

```python
ArticleIndex.search().similar_to("42")  # articles like article 42
ArticleIndex.search().similar_to("42", "57", fields=[ArticleIndex.body], terms=20)
```

`similar_to()` finds documents with text like the given documents, and leaves the given documents out. Combine it with filters and facets as usual.

Elasticsearch and OpenSearch run their native `more_like_this` query. Other backends emulate it: sift reads the documents, takes their `terms` most frequent words (default 12, at least three letters, without stopwords), and searches for those. That's one extra request.

For "close in meaning" rather than "shares words", use [vectors](vectors.md).

## Pick a backend for one search

A search runs on the first backend in the index's `Meta.backends`. `.using("alias")` picks another backend the index lives on:

```python
ArticleIndex.search("climate").using("postgres")
```

## When a backend can't do something

Each backend declares what it supports. A search that needs something its backend can't do raises `sift.UnsupportedFeature` before anything is sent, with the reason. When the engine refuses a request, sift raises `sift.BackendError` with the engine's message. See [Features per backend](../reference/backends/index.md) and [Exceptions](../reference/exceptions.md).

## Sync and async

Everything that talks to a backend has an async twin:

| Sync | Async |
|---|---|
| `search.execute()` | `await search.aexecute()` |
| `search.suggest(text)`, `results.suggest()` | `await search.asuggest(text)`, `await results.asuggest()` |
| `search.facet_values(field, text)` | `await search.afacet_values(field, text)` |
| `for hit in search.scan()` | `async for hit in search.ascan()` |
| `results.objects()` | `await results.aobjects()` |

Elasticsearch, OpenSearch, Typesense, Solr and Meilisearch use async HTTP clients. Django's PostgreSQL and SQLite backends run on Django's database thread through `sync_to_async`. PostgreSQL without Django uses an async engine when you set `async_url`; otherwise, and for SQLite and memory, async searches run in a worker thread.

## Next

- [Facets](facets.md)
- [Autocomplete and suggestions](autocomplete.md)
- [Relevance](relevance.md)
- [Search API reference](../reference/search-api.md)
