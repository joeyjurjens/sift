---
title: Relevance
description: Decide what ranks first - field weights, search profiles, popularity and recency boosts, synonyms, stopwords and pinned results.
---

sift gives you these tools, from simplest to most specific:

| Tool | Does | Example |
|---|---|---|
| Field boosts | A match in one field counts more | Title matches beat body matches |
| Search profiles | Each kind of search reads its own fields, weights and matching | Search page by words, codes exactly |
| Ranking boosts | A number or date lifts the score | Popular and recent articles rank higher |
| Synonyms | Searching one term also finds others | "tv" finds "television" |
| Stopwords | Common words are left out of queries | "the cabin" searches "cabin" |
| Curations | For one query, chosen documents come first or are hidden | "summer sale" shows the campaign page first |

In Django, the search console edits profiles, synonyms, stopwords and curations without a deploy. See [Search console](search-console.md#relevance).

## Field boosts

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)  # a match here counts three times
    summary = sift.TextField(boost=2)
    body = sift.TextField()
```

For one search, weigh fields differently with `fields=`:

```python
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(5), ArticleIndex.body]
)
```

## Search profiles

One value can be searched several ways: a product title by words on the search page, as you type in a suggestion box, and exactly for codes. A profile says what one kind of search reads: which fields, how much a match in each counts, and how each matches.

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


ProductIndex.search("copper ket")  # reads "main"
ProductIndex.search().query("AB-123", profile="codes")
```

- **`main`** is what plain text searches read. **`autocomplete`** is what `sift.Autocomplete` reads. An index without its own gets them from its fields: the searchable ones with their boosts, and the `autocomplete=True` ones.
- **Matching:** `WORDS` (the default, any order), `PREFIX` (as you type), `FUZZY` (despite typos), `PHRASE` (together, in order). A profile that mixes them searches each way and adds up the scores.
- **Search boxes** read `main`. `QueryField(profile="codes")` or `python_sift.params.Query(profile="codes")` picks another.
- **Meilisearch and Typesense** take one query per search, so a profile becomes one query over all its fields. Typesense matches each field as a prefix or not as the profile says. Meilisearch always tolerates typos and matches the last word as a prefix in all fields when any field is `PREFIX`. Phrase entries are matched as words on both.

A profile set in the search console replaces the code's profile of the same name, or adds a new one.

## Ranking boosts: popularity and recency

Let a number (sales, rating, views) or a date (recency) lift the relevance score:

```python
import datetime as dt

ProductIndex.search("tent").boost(ProductIndex.sales)
ArticleIndex.search("election").boost(
    ArticleIndex.published_at, half_life=dt.timedelta(days=30)
)
ProductIndex.search().boost(
    ProductIndex.sales, weight=0.5
)  # no text: boosts order the results
```

| Boost by | The score is multiplied by |
|---|---|
| A number | `1 + weight × ln(1 + value)`: the lift grows ever more slowly |
| A date | `1 + weight × 0.5^(age / half_life)`: the lift halves every `half_life` |

Several boosts add up. Documents without a value aren't lifted. The field must be `filterable` or `sortable`.

Elasticsearch and OpenSearch use `function_score`, Solr a function query, and PostgreSQL, SQLite and memory compute the same formula in SQL or Python. Meilisearch and Typesense have no per-query numeric scoring, so `boost()` raises `UnsupportedFeature` there. Use their own ranking settings instead; see [Meilisearch](../reference/backends/meilisearch.md#ranking) and [Typesense](../reference/backends/typesense.md#ranking).

## Synonyms

Rules use the Solr and Elasticsearch format, one rule per line:

| Rule | Kind | Effect |
|---|---|---|
| `tv, television, telly` | Equivalent | Searching any of them finds all of them |
| `i-pod, ipod touch => ipod` | One way | The terms on the left are searched as the term on the right |

- A term can have up to four words (`new york, nyc`). Longer terms are matched first.
- Case and punctuation are ignored.
- Only `Match` text is expanded. Phrases, fuzzy and autocomplete queries are searched as typed.
- With `Operator.AND`, every term is still required, through any of its synonyms.

In Django, manage them in the search console, per index or for every index. Without Django, supply them in code:

```python
from python_sift.query import synonyms

rules = synonyms.parse(["tv, television, telly", "i-pod => ipod"])
synonyms.rules.use(lambda index: rules)  # or rules per index
```

Calling `use()` again replaces the rules. On Meilisearch, Typesense and Solr, which apply synonyms themselves, push changed rules with `backend.set_synonyms(index, rules)`. The admin does this for you.

## Stopwords

Stopwords are words left out of searches ("the", "a", "of"), so they don't match nearly everything.

```python
from python_sift.query import stopwords

stopwords.rules.use(lambda index: stopwords.parse("the, a, of, and"))
```

Phrase searches keep every word. A search made only of stopwords is kept as typed. PostgreSQL already drops its language's stopwords through its `config` option; your list adds to that.

## Curations: pinned and hidden results

A curation changes the results for one query. Pinned documents come first, in the order given, as long as they pass the search's filters. Hidden documents are left out.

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

| Option | Meaning |
|---|---|
| `query` | The words it's for. Empty: searches without text, such as a category page. |
| `match` | `MatchType.EXACT`: the query is exactly these words. `MatchType.CONTAINS`: it contains them, in order. |
| `pinned` | Document ids to put first, in this order |
| `hidden` | Document ids to leave out |
| `when` | `(field, value)`: only where the search is narrowed to that value, by a filter or a ticked facet. A curation with `when` wins over one without. |

Curations match the words as typed, before synonyms, so a curation for "tv" doesn't also fire for "television".

Curations apply to text searches however the profile reads the text, also when it mixes kinds of matching (for example words and `PREFIX`). They're skipped for queries built from nodes that aren't one typed text, such as `Phrase("a") | Match("b")`.

In Django, the console's **Merchandising** section edits curations with a document finder, drag-to-order pins, a preview and a schedule. A curation can also redirect a search to a page (`/help/returns/` for "returns"). Search views then answer with a redirect, and JSON views with `{"redirect": url}`. Set `follow_redirects = False` on a view to turn that off.

Pinning works on every backend. OpenSearch and Solr emulate it with constant scores that outrank everything else. Meilisearch emulates it with one extra request before the search.

## How the rules apply

Before a search reaches its backend, sift passes it through rewriters, in this order:

1. Curations, on the words as typed
2. Stopwords
3. Synonyms

| | Meilisearch, Typesense, Solr | Other backends |
|---|---|---|
| Synonyms | Pushed into the engine's settings | Query expansion |
| Stopwords | Pushed into the engine's settings | Removed from the query |
| Curations | Rewritten into the query | Rewritten into the query |

`search.rewritten()` shows the search the backend will receive. `.without_rewrites()` skips rewriting for one search.

### Your own rewriter

A rewriter receives the index, the search spec and the backend, and returns a spec:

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

For rules that depend on the request (the user, the tenant), filter in the view instead. See [Security](security.md#scope-searches-per-user).

## Next

- [Search console](search-console.md#relevance): edit all of this in the admin
- [Languages](languages.md)
- [Analytics](analytics.md): find searches that need a synonym or a curation
