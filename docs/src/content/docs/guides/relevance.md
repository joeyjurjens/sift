---
title: Relevance
description: Control what ranks first with field boosts, search profiles, ranking boosts, synonyms, stopwords and curations.
---

This page covers the ways to influence which results rank first. They range from simple to specific:

| Tool | What it does | Example |
|---|---|---|
| Field boosts | Make a match in one field count more than in another | A match in the title beats a match in the body |
| Search profiles | Give each kind of search its own fields, weights and matching | The search page matches words, a code lookup matches exactly |
| Ranking boosts | Raise the score by a number or a date | Popular and recent articles rank higher |
| Synonyms | Make one term also find others | "tv" finds "television" |
| Stopwords | Leave common words out of queries | "the cabin" searches for "cabin" |
| Curations | Put chosen documents first for a query, or hide them | "summer sale" shows the campaign page first |

In Django, admins can edit profiles, synonyms, stopwords and curations in the search console without a deploy. See [Search console](../django/search-console.md#ranking-and-synonyms).

## Field boosts

A field's `boost` multiplies the weight of a match in that field:

```python
import python_sift as sift


class ArticleIndex(sift.Index):
    title = sift.TextField(boost=3)  # a match here counts three times
    summary = sift.TextField(boost=2)
    body = sift.TextField()

    class Meta:
        name = "articles"
```

To weigh fields differently for one search, pass `fields`:

```python
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(5), ArticleIndex.body]
)
```

## Search profiles

The same field is often searched in more than one way. A product title is matched by words on the search page and as a prefix in a suggestion box, while a product code is matched as a whole value.

A search profile describes one kind of search. It lists the fields to search, how much a match in each counts, and how each field matches.

```python
import python_sift as sift


class ProductIndex(sift.Index):
    title = sift.TextField()
    title_typed = sift.TextField(variant_of="title")
    sku = sift.KeywordField(
        searchable=True, normalizer=sift.Normalizer("lowercase", sift.Remove(" -"))
    )

    main = sift.Profile(
        sift.Searched(title, boost=3),
        sift.Searched(title_typed, match=sift.Matching.PREFIX),
        sift.Searched(sku, boost=10),
        label="Search page",
    )
    lookup = sift.Profile(sift.Searched(sku, match=sift.Matching.PREFIX))

    class Meta:
        name = "products"


ProductIndex.search("copper ket")  # uses the "main" profile
ProductIndex.search().query("ab 12", profile="lookup")  # finds "AB-123"
```

Two profile names have a special meaning. Plain text searches use `main`, and `sift.Autocomplete` queries use `autocomplete`. If an index doesn't define them, sift builds them from the fields. `main` then searches the searchable fields with their boosts, and `autocomplete` searches the fields declared with `autocomplete=True`.

Each entry in a profile matches in one of these ways:

| `sift.Matching` | Matches |
|---|---|
| `WORDS` | The words in any order. This is the default. |
| `PREFIX` | As you type, with the last word as a prefix |
| `FUZZY` | Despite typos |
| `PHRASE` | The words together, in order |

A keyword field, such as `sku` above, matches the typed text as a whole value after its normalizer. `WORDS` matches the exact value and `PREFIX` also matches values that start with the text. See [Keyword fields in text searches](fields.md#keyword-fields-in-text-searches).

A profile that mixes kinds of matching searches each way and adds up the scores.

A profile also says how many of the typed words a result needs, in its `WORDS` fields, and whether to drop words from the end when nothing has enough of them:

```python
main = sift.Profile(
    sift.Searched(title, boost=3),
    sift.Searched(description),
    words=sift.Words.ALL_BUT_ONE,
    relax=True,
)
```

| `sift.Words` | A result needs |
|---|---|
| `ANY` | Any of the words, with more of them ranking higher. This is the default. |
| `ALL` | Every word |
| `ALL_BUT_ONE` | Every word but one |
| `MOST` | Three in four of the words, rounded down |

`ALL_BUT_ONE` and `MOST` work on every engine. Where the engine can't count words, as on Meilisearch and Typesense, sift counts them itself, and refuses a search with too many matches to count. See [How many of the words a result needs](searching.md#how-many-of-the-words-a-result-needs).

Search boxes use `main`. To use another profile, pass `profile` to `python_sift.params.Query`.

### Profiles on Meilisearch and Typesense

Meilisearch and Typesense take a single query per search. A profile with only text fields normally becomes one query over all of them. For [keyword fields](fields.md#keyword-fields-in-text-searches), sift searches each value separately and combines the results.

Typesense matches each field as a prefix or not, as the profile says.

Meilisearch always tolerates typos. If any field in the profile is `PREFIX`, Meilisearch matches the last word as a prefix in every field.

On both engines, `PHRASE` entries are matched as words.

## Hiding weak matches

`cutoff()` keeps hits above a score threshold, including ties. It applies the threshold after ranking boosts and before paging, so a page can include matches from further down the original ranking.

```python
from python_sift.cutoff import cutoff

search = ProductIndex.search("tent").page(1, size=12)
results = cutoff(search, fraction=0.6)
```

`fraction=0.6` keeps hits scoring at least 60% of the best unpinned hit. Pins stay in place and don't set the threshold. `minimum=2` requires an absolute score of at least 2. Give both to require both; a threshold you leave out drops nothing. Scores depend on the engine, query and index: test a cutoff against [known searches](testing-relevance.md) before choosing it.

Some rankings can score below zero, such as dot products of vectors that aren't unit length. Without a threshold those hits stay; `minimum=0` drops them, and `minimum` itself can be negative. `fraction` works from the best score's distance to zero, so the best hit always meets it:

| Best score | `fraction=0.75` keeps scores of at least | `fraction=1` | `fraction=0` |
|---|---|---|---|
| 4 | 3 | 4 | 0 |
| 0 | 0 | 0 | 0 |
| -4 | -5 | -4 | -8 |

`results.total` and facet counts include only qualifying documents. Each selected multi-select facet gets its own ranking without that facet's selection, including its own best score for `fraction`. `await acutoff(search, ...)` does the same asynchronously.

Each ranking must fit in 10,000 hits and the engine's result window. Every page reads the whole ranking. Missing scores, incomplete rankings and inexact totals raise `UnsupportedFeature`. Use a scored search with page numbers; `collapse()`, `pick_within()`, `after()` and `snapshot()` aren't supported.

## Words close together

Use `boost_proximity()` to reward a phrase without making it mandatory:

```python
results = (
    ProductIndex.search("desk lamp")
    .boost_proximity(ProductIndex.title, weight=2)
    .execute()
)
```

With equal starting scores, “Desk lamp” gets three times its score, “Desk reading lamp” twice its score, and “Lamp for a desk” keeps its score. The lift is `weight / (1 + intervening words)` for the closest occurrence of all the words in order. It adds to number, date and distance lifts. `weight` must be positive and at most 1,000.

The comparison uses the original words, ignoring case and punctuation. Synonyms, stemming, partial words and spelling tolerance can find matches but don't earn this lift. Repeated words need separate occurrences. Words in different list entries don't combine. A query with fewer than two words earns no lift.

With `UserQuery`, excluded words don't contribute. The closest complete combination of `or` alternatives wins, keeping quoted phrases together. For example, `desk lamp or light -red` rewards “desk lamp” and “desk light”. Translated fields use the displayed fallback if the chosen language has no value.

sift reads the searchable text field even when `only()` leaves it out of the results. Every page ranks all matches, up to 10,000 or the engine's smaller result window. Incomplete rankings raise `UnsupportedFeature`. Use relevance order, page numbers or position cursors. A field-only sort ignores this boost. Hybrid queries and snapshots don't support it.

## Ranking boosts

Use [`boost_distance()`](distance-ranking.md) to promote nearby results. Its lift adds to the number and date boosts below.

To promote or demote matches of a filter, use [`boost_if()`](conditional-ranking.md). For example, `.boost_if(ProductIndex.stock == 0, factor=0.2)` keeps sold-out products in the results at a fifth of their score.

`boost()` lets a number or a date raise the relevance score. Use a number such as sales, rating or views for popularity, and a date for recency.

```python
import datetime as dt

ProductIndex.search("tent").boost(ProductIndex.sales)
ArticleIndex.search("election").boost(
    ArticleIndex.published_at, half_life=dt.timedelta(days=30)
)
```

Without text there is no relevance score, so boosts decide the order on their own:

```python
ProductIndex.search().boost(ProductIndex.sales, weight=0.5)
```

The score is multiplied by a factor that depends on the value:

| Boost by | Score multiplied by |
|---|---|
| A number | `1 + weight × ln(1 + value)`. Each extra unit adds less than the one before. |
| A date | `1 + weight × 0.5^(age / half_life)`. The lift halves every `half_life`. |

Several boosts add up. Missing values and negative numbers give no lift. Future dates have age zero. Give a positive `half_life` for dates and a positive `weight` of at most 1,000. Elasticsearch and OpenSearch round the half-life to milliseconds (at least one). The field must be `filterable` or `sortable`.

Elasticsearch and OpenSearch use `function_score`, and Solr uses a function query. PostgreSQL, SQLite and the memory backend compute the same formula in SQL or Python.

Meilisearch and Typesense can't multiply a score per query, so sift fetches every match in batches and applies the boosts before cutting out a page. A popular item can move from last place to first. This costs up to 40 requests for one page on Typesense. For more than 10,000 hits, an engine limit, or an inexact total, sift raises `UnsupportedFeature` rather than ranking only part of the results. For broad searches, narrow the matches with a filter or use a field sort. See [Meilisearch](../reference/backends/meilisearch.md#ranking) and [Typesense](../reference/backends/typesense.md#ranking).

## Synonyms

Synonym rules use the format of Solr and Elasticsearch, with one rule per line:

| Rule | Kind | Effect |
|---|---|---|
| `tv, television, telly` | Equivalent | Searching any of the terms finds all of them |
| `i-pod, ipod touch => ipod` | One-way | The terms on the left are searched as the term on the right |

A term can have up to four words, as in `new york, nyc`. Longer terms are matched first. Case and punctuation are ignored.

Only `Match` text is expanded. Phrase, fuzzy and autocomplete queries are searched as typed.

With `Operator.AND`, every term is still required. A term can be satisfied by any of its synonyms.

Supply the rules in code:

```python
from python_sift.query import synonyms

rules = synonyms.parse(["tv, television, telly", "i-pod => ipod"])
synonyms.rules.use(lambda index, language: rules)
```

The function receives the index and the language the search reads its text in, so you can return different rules per index and per language. Calling `use()` again replaces the rules.

The language is the partition's for an [index per language](languages.md), and the search's (else the active one) for an index with translated fields. It's `None` for an index without languages. Engines that apply synonyms themselves get one index's rules at once: an index per language gets its language's rules, and an index holding several languages gets every language's rules, with `None` as the language.

```python
dutch = synonyms.parse(["fiets, rijwiel"])
english = synonyms.parse(["bike, bicycle"])
synonyms.rules.use(lambda index, language: dutch if language == "nl" else english)
```

Meilisearch, Typesense and Solr apply synonyms themselves. sift gives them the rules when it sets an index up. After you change the rules, push them with `backend.set_synonyms(index, rules)`.

## Stopwords

Stopwords are common words such as "the", "a" and "of". Left in a query, they match nearly every document. sift removes them from queries:

```python
from python_sift.query import stopwords

stopwords.rules.use(lambda index, language: stopwords.parse("the, a, of, and"))
```

Only `Match` text loses its stopwords. Phrase, fuzzy and autocomplete queries keep every word. A query made only of stopwords is searched as typed.

Meilisearch, Typesense and Solr remove stopwords themselves. sift gives them the list when it sets an index up, and `backend.set_stopwords()` pushes changes.

PostgreSQL already drops its language's stopwords through its `config` option. Your list adds to those.

## Curations

A curation changes the results of one query. It can pin documents to the top and hide others.

```python
from python_sift.query import curation
from python_sift.query.curation import Curation, MatchType

curation.rules.use(
    lambda index, language: [
        Curation("summer sale", pinned=("42", "17")),
        Curation("tv", MatchType.CONTAINS, hidden=("99",)),
        Curation("", pinned=("7",), when=("category", "shoes")),
    ]
)
```

Pinned documents come first, in the order given, as long as they pass the search's filters. They appear even if they don't match the text. Pinning puts them first when results are ordered by relevance, which is the default for searches with text. Hidden documents are left out.

| Option | Meaning |
|---|---|
| `query` | The words the curation is for. An empty query applies to searches without text, such as a category page. |
| `match` | `MatchType.EXACT` (the default) when the query must be exactly these words. `MatchType.CONTAINS` when it must contain them, in order. |
| `pinned` | Document ids to put first, in this order |
| `hidden` | Document ids to leave out |
| `when` | A `(field, value)` pair. The curation then only applies where the search is narrowed to that value, by a filter or a selected facet value. A curation with `when` wins over one without. |

Curations match the words as they were typed, before synonyms are applied. A curation for "tv" doesn't fire for "television".

Curations apply to text searches whichever profile reads the text, including profiles that mix kinds of matching. They don't apply to queries built from several nodes, such as `Phrase("a") | Match("b")`, because there is no single typed text to match.

Pinning works on every backend. OpenSearch and Solr emulate it with constant scores that outrank every other hit. Meilisearch emulates it with one extra request before the search.

## The order in which rules apply

Before a search reaches its backend, sift passes it through rewriters. Curations need the words as typed, so they must run before stopwords and synonyms.

The rules always apply in this order, whichever `rules.use()` you call first:

1. Curations
2. Stopwords
3. Synonyms

Rewriters you register yourself with `sift.register_rewriter` run before these rules, in the order you register them.

Some engines handle synonyms and stopwords themselves:

| | Meilisearch, Typesense, Solr | Other backends |
|---|---|---|
| Synonyms | Pushed into the engine's settings | Expanded in the query |
| Stopwords | Pushed into the engine's settings | Removed from the query |
| Curations | Rewritten into the query | Rewritten into the query |

`search.rewritten()` returns the search as the backend will receive it. `search.without_rewrites()` skips the rewriters for one search.

### Writing a rewriter

A rewriter is a function that receives the index, the search spec and the backend, and returns a spec. Register it with `sift.register_rewriter`:

```python
import dataclasses

import python_sift as sift


@sift.register_rewriter
def hide_embargoed(index, spec, backend):
    """Every article search leaves out embargoed articles."""
    if index is ArticleIndex:
        embargo = ~(ArticleIndex.status == "embargoed")
        return dataclasses.replace(spec, filters=(*spec.filters, embargo))
    return spec
```

Rewriters apply to every search, so they can't see who is searching. For rules that depend on the request, such as the user or the tenant, add a filter in the view instead. See [Security](security.md#scoping-searches).

## See also

- [Testing relevance](testing-relevance.md), to check what a new ranking improves and what gets worse

- [Search console](../django/search-console.md#ranking-and-synonyms), to edit these settings in the Django admin
- [Languages](languages.md)
- [Analytics](../django/analytics.md), to find searches that need a synonym or a curation
