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

The examples on this page work without Django. In Django, the search console can edit profiles, synonyms, stopwords and curations without a deploy. See [Search console](search-console.md#relevance).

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

The same field is often searched in more than one way. A product title is matched by words on the search page and as a prefix in a suggestion box, while product codes are matched exactly.

A search profile describes one kind of search. It lists the fields to search, how much a match in each counts, and how each field matches.

```python
class ProductIndex(sift.Index):
    title = sift.TextField()
    title_typed = sift.TextField(variant_of="title")
    sku = sift.TextField()

    main = sift.Profile(
        sift.Searched(title, boost=3),
        sift.Searched(title_typed, match=sift.Matching.PREFIX),
        sku,
        label="Search page",
    )
    codes = sift.Profile(sift.Searched(sku, match=sift.Matching.PHRASE))

    class Meta:
        name = "products"


ProductIndex.search("copper ket")  # uses the "main" profile
ProductIndex.search().query("AB-123", profile="codes")
```

Two profile names have a special meaning. Plain text searches use `main`, and `sift.Autocomplete` queries use `autocomplete`. If an index doesn't define them, sift builds them from the fields. `main` then searches the searchable fields with their boosts, and `autocomplete` searches the fields declared with `autocomplete=True`.

Each entry in a profile matches in one of these ways:

| `sift.Matching` | Matches |
|---|---|
| `WORDS` | The words in any order. This is the default. |
| `PREFIX` | As you type, with the last word as a prefix |
| `FUZZY` | Despite typos |
| `PHRASE` | The words together, in order |

A profile that mixes kinds of matching searches each way and adds up the scores.

Search boxes use `main`. To use another profile, pass `profile` to `python_sift.params.Query`, or to `QueryField` in a Django form.

### Profiles on Meilisearch and Typesense

Meilisearch and Typesense take a single query per search. On these engines a profile becomes one query over all its fields.

Typesense matches each field as a prefix or not, as the profile says.

Meilisearch always tolerates typos. If any field in the profile is `PREFIX`, Meilisearch matches the last word as a prefix in every field.

On both engines, `PHRASE` entries are matched as words.

In Django, a profile set in the search console replaces the profile of the same name from code, or adds a new one.

## Ranking boosts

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

Several boosts add up. Documents without a value aren't lifted. The field must be `filterable` or `sortable`.

Elasticsearch and OpenSearch use `function_score`, and Solr uses a function query. PostgreSQL, SQLite and the memory backend compute the same formula in SQL or Python.

Meilisearch and Typesense have no numeric scoring per query, so `boost()` raises `UnsupportedFeature` there. Use their own ranking settings instead. See [Meilisearch](../reference/backends/meilisearch.md#ranking) and [Typesense](../reference/backends/typesense.md#ranking).

## Synonyms

Synonym rules use the format of Solr and Elasticsearch, with one rule per line:

| Rule | Kind | Effect |
|---|---|---|
| `tv, television, telly` | Equivalent | Searching any of the terms finds all of them |
| `i-pod, ipod touch => ipod` | One-way | The terms on the left are searched as the term on the right |

A term can have up to four words, as in `new york, nyc`. Longer terms are matched first. Case and punctuation are ignored.

Only `Match` text is expanded. Phrase, fuzzy and autocomplete queries are searched as typed.

With `Operator.AND`, every term is still required. A term can be satisfied by any of its synonyms.

Without Django, supply the rules in code:

```python
from python_sift.query import synonyms

rules = synonyms.parse(["tv, television, telly", "i-pod => ipod"])
synonyms.rules.use(lambda index: rules)
```

The function receives the index, so you can return different rules per index. Calling `use()` again replaces the rules.

Meilisearch, Typesense and Solr apply synonyms themselves. sift gives them the rules when it sets an index up. After you change the rules, push them with `backend.set_synonyms(index, rules)`.

In Django, you manage synonyms in the search console, per index or for every index. The console pushes changes to the engines for you.

## Stopwords

Stopwords are common words such as "the", "a" and "of". Left in a query, they match nearly every document. sift removes them from queries:

```python
from python_sift.query import stopwords

stopwords.rules.use(lambda index: stopwords.parse("the, a, of, and"))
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
    lambda index: [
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

### Curations in Django

The **Merchandising** section of the search console edits curations. It has a document finder, drag-and-drop ordering of pinned documents, a preview and a schedule.

A curation made in the console can also redirect a search to a page, for example "returns" to `/help/returns/`. Search views then answer with a redirect, and JSON views answer with `{"redirect": url}`. Set `follow_redirects = False` on a view to turn redirects off.

## The order in which rules apply

Before a search reaches its backend, sift passes it through rewriters. Curations need the words as typed, so they must run before stopwords and synonyms.

django-sift applies its rules in this order:

1. Curations
2. Stopwords
3. Synonyms

Without Django, rewriters run in the order they were first registered, and `rules.use()` registers them. Call `curation.rules.use()` before `stopwords.rules.use()` and `synonyms.rules.use()` to get the same order.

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

Rewriters apply to every search, so they can't see who is searching. For rules that depend on the request, such as the user or the tenant, add a filter in the view instead. See [Security](security.md#scope-searches-per-user).

## See also

- [Search console](search-console.md#relevance), to edit these settings in the Django admin
- [Languages](languages.md)
- [Analytics](analytics.md), to find searches that need a synonym or a curation
