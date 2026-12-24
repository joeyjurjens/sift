---
title: Relevance
description: Control what ranks first with field boosts, search profiles, ranking boosts, ranking rules, popularity, synonyms, stopwords and curations.
---

This page covers the ways to influence which results rank first. They range from simple to specific:

| Tool | What it does | Example |
|---|---|---|
| Field boosts | Make a match in one field count more than in another | A match in the title beats a match in the body |
| Search profiles | Give each kind of search its own fields, weights and matching | The search page matches words, a code lookup matches exactly |
| Ranking boosts | Raise the score by a number or a date | Popular and recent articles rank higher |
| Ranking rules | Move documents that match a condition up or down, for all searches or for some | In-stock products come first |
| Popularity | Rank what visitors click and buy higher | A product people keep buying comes first among equal matches |
| Synonyms | Make one term also find others | "tv" finds "television" |
| Stopwords | Leave common words out of queries | "the cabin" searches for "cabin" |
| Curations | Put chosen documents first for a query, or hide them | "summer sale" shows the campaign page first |

In Django, admins can edit profiles, ranking rules, synonyms, stopwords and curations in the search console without a deploy. See [Search console](../django/search-console.md#ranking-and-synonyms).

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

Meilisearch and Typesense can't count words, so `ALL_BUT_ONE` and `MOST` raise `UnsupportedFeature` there. See [How many of the words a result needs](searching.md#how-many-of-the-words-a-result-needs).

Search boxes use `main`. To use another profile, pass `profile` to `python_sift.params.Query`.

### Profiles on Meilisearch and Typesense

Meilisearch and Typesense take a single query per search. A profile with only text fields becomes one query over all of them. For [keyword fields](fields.md#keyword-fields-in-text-searches), sift adds a search for the whole value and puts what it finds first.

Typesense matches each field as a prefix or not, as the profile says.

Meilisearch always tolerates typos. If any field in the profile is `PREFIX`, Meilisearch matches the last word as a prefix in every field.

On both engines, `PHRASE` entries are matched as words.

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

### Boosts on Meilisearch and Typesense

Both engines take `boost_if()` and `boost_exact()`. Only Typesense takes `boost()` and `boost_distance()`. A boost does something different on each:

| | Meilisearch | Typesense |
|---|---|---|
| `boost_if()`, `boost_exact()` | Multiplies the ranking score, so a strong boost can put a weaker match first | Orders hits that match equally well, those with a condition first. Never lifts a weaker match. |
| `boost()`, `boost_distance()` | Raise `UnsupportedFeature`. Rank by a field through `rankingRules` in the backend's `index_settings`. | One per search. It orders by the value itself, so `weight` and `half_life` have no effect. |
| Conditions in one search | At most 5 | At most 5 |
| Also refused | `boost_if()` without text, together with `collapse()` or after another sort field, on an index that ranks by a field | More than 3 sort keys, and `startswith()` as a condition |

Typesense sorts by at most 3 keys: relevance, the conditions, the value and every other `order_by()` field take one each. Join conditions that get the same factor with `|` to use fewer.

Boosts take no extra round of requests, however many documents match, so what works in development works in production. On Meilisearch, conditions with `match()`, nearest-vector searches, and later pages without search words on an index that ranks by a field (such as a `PopularityField`) each add a round. `backend.can_boost(index, search.spec)` says whether a backend takes the boosts of a search, and `backend.features.limits.max_boost_conditions` and `max_boost_values` are the limits. The features are `RANKING_BOOST` (`boost()`, `boost_distance()`), `RANKING_BOOST_IF` (`boost_if()`, `boost_exact()`) and `RANKING_BOOST_SCORE` (boosts multiply the score). See [Features per backend](../reference/backends/index.md).

## Order equally good matches by a field

A search for "shirt" can match thousands of products equally well. Sort by relevance first and by a field second, and the field decides between them:

```python
ProductIndex.search("shirt").order_by(sift.score.desc(), ProductIndex.sales.desc())
```

This never puts a weaker match above a better one, unlike a boost. It works over all matches, in a single request.

It is most useful on Typesense, where many matches get the same score. Elasticsearch, OpenSearch, Solr, PostgreSQL and SQLite compute finer scores that rarely tie, so use [`boost()`](#ranking-boosts) there. Meilisearch only takes relevance last in `order_by()`. There, add the field to the index's [ranking rules](../reference/backends/meilisearch.md#ranking), or give the index a [`PopularityField`](../django/popularity.md), which does it for you.

## Ranking rules

A ranking rule moves the documents that match a condition up or down, for every search or for some. Use it for what a site owner wants, such as "in stock first" or "sale items lower". It is a [`boost_if()`](conditional-ranking.md) that you set once instead of on each search.

```python
from python_sift.query import ranking_rules
from python_sift.query.ranking_rules import RankingRule

ranking_rules.rules.use(
    lambda index, language: [
        RankingRule(ProductIndex.in_stock == True, factor=5),
        RankingRule(ProductIndex.on_sale == True, factor=0.5, query="gift"),
    ]
)
```

The function receives the index and the language of the search, as for [synonyms](#synonyms). Calling `use()` again replaces the rules.

| Option | Meaning |
|---|---|
| `condition` | The documents it moves: a filter such as `ProductIndex.in_stock == True`. It can't contain text. |
| `factor` | What their score is multiplied by, from 0.001 to 1000. Above 1 moves them up, below 1 down. |
| `query` | The words the rule is for. Empty means every search, with or without text. |
| `match` | `MatchType.EXACT` (the default) when the visitor typed exactly these words, `MatchType.CONTAINS` when they typed them in order among others. |
| `when` | A `(field, value)` pair. The rule then only applies where the search is narrowed to that value, as for a [curation](#curations). |

Like curations, `query` is compared with the words as typed, before synonyms.

Every rule that applies to a search counts, and their factors multiply. A document that is in stock (×5) and on sale in a "gift" search (×0.5) is multiplied by 2.5.

A rule moves documents, but a much better match can still come first. On Typesense, which can't multiply a score, a rule only orders the documents that match equally well.

Rules apply where relevance decides the order. They don't apply to a search sorted by a field, to a search with `without_rewrites()`, or to a `scan()` without text.

The people who write rules can't always see what an engine or an index allows, so a rule that can't work is left out of the search and logged once, and never raises. `ranking_rules.problem(index, backend, rule)` says why a rule is left out, or returns `""`. A rule is left out when:

- its field is gone or isn't stored for filtering,
- the engine can't filter by its condition,
- the engine counts no more conditions in one search. Meilisearch and Typesense use the first 5 rules, in the order given. See [Boosts on Meilisearch and Typesense](#boosts-on-meilisearch-and-typesense).

If an engine still refuses a search because of the rules, or because of [popularity](../django/popularity.md), sift logs why and runs the search again without them. A search that fails for another reason, such as a timeout, fails as usual.

In Django, admins write these rules in the search console, without a deploy. See [Move up or down](../django/search-console.md#move-up-or-down).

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

1. Ranking rules
2. Curations
3. Stopwords
4. Synonyms

Ranking rules come first because a curation wraps the query. Their words are matched as typed, like a curation's.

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
