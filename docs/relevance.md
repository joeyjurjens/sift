# Relevance tuning: synonyms, stopwords, curations

Three tools change what a search finds without reindexing anything:

| Tool | Does | Example |
|---|---|---|
| **Synonyms** | Searching one term also finds others | "tv" finds "television" |
| **Stopwords** | Common words are left out of queries | "the cabin" searches "cabin" |
| **Curations** | For one query, chosen documents come first or are hidden | "summer sale" shows the campaign page first |

With Django, all three are managed in the admin. Without Django, you supply them in code. Either way, they apply to every search on every backend.

- [How they apply](#how-they-apply)
- [Synonyms](#synonyms)
- [Stopwords](#stopwords)
- [Curations](#curations)
- [Custom rewriters](#custom-rewriters)

## How they apply

Before a search reaches its backend, sift passes it through **rewriters** in this order:

1. **Curations** match the words as typed, so a curation for "tv" doesn't also fire for "television".
2. **Stopwords** are removed.
3. **Synonyms** are expanded.

Where an engine has the feature natively, sift gives it the rules instead of rewriting the query:

| | Meilisearch, Typesense | Every other backend |
|---|---|---|
| Synonyms | pushed into the engine's synonym settings | query expansion |
| Stopwords | pushed into the engine's stopword settings | removed from the query |
| Curations | rewritten into the query (pinned results, hidden ids) | same |

- **When native rules are pushed:** whenever the rules change, and whenever an index is set up or rebuilt.
- **The result cache** needs no extra invalidation, because the rewritten query is part of the cache key.
- **To see or skip rewriting:** `search.rewritten()` shows the spec the backend will receive, and `.without_rewrites()` skips rewriting for one search.
- **The admin's search preview** shows what the rules changed in a search.

## Synonyms

Rules use the common Solr/Elasticsearch format, one rule each:

- `tv, television, telly`: **equivalents**. Searching any of them finds all of them.
- `i-pod, ipod touch => ipod`: **one way**. The terms on the left are searched as the term on the right.

How rules are applied:

- **Multi-word terms.** A term can have up to four words (`new york, nyc`), and longer terms are matched first.
- **Normalising.** Case and punctuation are ignored.
- **Which queries.** Only `Match` text is expanded; phrases, fuzzy and autocomplete queries are searched as typed.
- **AND.** With `Operator.AND`, every term is still required, through any of its synonyms.

**Django:** each index's **Relevance** section in the [search console](django/admin.md#relevance) lists the rules that apply to it, each with what it does ("“telly” → tv, television, telly"), and adds, edits, turns off and deletes them in place. A rule applies to one index or to every index. Invalid rules are refused with the reason. **Try a search** there shows what a search becomes; Insights' **Add synonyms** starts a rule from a search that found nothing.

**Without Django:**

```python
from sift.query import synonyms

rules = synonyms.parse(["tv, television, telly", "i-pod => ipod"])
synonyms.rules.use(lambda index: rules)  # or a function returning rules per index
```

Calling `use()` again replaces the rules (likewise for stopwords and curations). When rules change, call `backend.set_synonyms(index, rules)` for native engines.

## Stopwords

Stopwords are words to leave out of searches ("the, a, of, and"), so they don't match nearly everything.

- **What's kept.** Phrase searches keep every word, and a search made only of stopwords is kept as typed.
- **PostgreSQL** already drops its language's stopwords through `config`; lists here add to that.

**Django:** each index's **Relevance** section edits the index's own stopwords and shows those for every index (kept as admin **Stopword lists**).

**Without Django:**

```python
from sift.query import stopwords

stopwords.rules.use(lambda index: stopwords.parse("the, a, of, and"))
```

## Curations

A curation changes the results for one query:

- **Pinned documents** come first, in the order given, as long as they pass the search's filters.
- **Hidden documents** are left out.

It matches when the query is **exactly** its words, or **contains** them in order. A curation with **no query** is for pages nobody typed into: a category page, a landing page, every listing.

**Where:** a curation can be limited to where the results are narrowed to one value of a field, `when=("category", "shoes")`: the shoe category's pages (a filter the view applies) and searches where the visitor ticked "shoes". Pins for a category page are a curation with no query and a `when`; one with a `when` wins over one without. Pinning without text uses `Pinned(ids, Everything())`, which every backend supports.

**Redirects** (Django): a curation can send a search to a page instead of results, "returns" to `/help/returns/`. Search views answer with a redirect, JSON views with `{"redirect": url}` (sift.js follows it); searches made while typing (`sift_typing`) and searches with filters ticked still show results. `SearchView.follow_redirects = False` turns it off.

**Django:** each index's **Merchandising** section in the [search console](django/admin.md#merchandising) lists its curations, active, scheduled, ended or off, and edits one per page:
- **Finding documents:** search the index and pin or hide what you find, instead of typing ids; pinned ones are dragged into order or moved with their arrows. (Without JavaScript, the ids are edited as lines.)
- **Preview:** the first results for the search with the curation as it stands, saved or not, as if it were active now.
- **Scheduling:** "active from" and "active until" limit a curation to a period, e.g. a campaign.
- **One per search and place:** a second curation for the same words, match and "where" is refused; change the first.
- **Elsewhere:** the search preview pins or hides a result for a search in one click, and Insights offers **Curate** on each search.

**Without Django:**

```python
from sift.query import curation
from sift.query.curation import Curation, MatchType

curation.rules.use(
    lambda index: [
        Curation("summer sale", pinned=("42", "17")),
        Curation("tv", MatchType.CONTAINS, hidden=("99",)),
        Curation("", pinned=("7",), when=("category", "shoes")),  # the shoe pages
    ]
)
```

Pinning works on every backend: natively on Elasticsearch and Typesense, and emulated on the others.

## Custom rewriters

Rewriters are open to code too. Each one receives the index, the spec and the backend that will run it, and returns a spec:

```python
import dataclasses

import sift


@sift.register_rewriter
def hide_embargoed(index, spec, backend):
    """Every article search leaves out embargoed articles, however it was built."""
    if index is ArticleIndex:
        embargo = ~(ArticleIndex.category == "embargoed")
        return dataclasses.replace(spec, filters=(*spec.filters, embargo))
    return spec
```

For visibility rules that depend on the request (users, tenants), filter in the view that serves the search; see [Security](security.md).
