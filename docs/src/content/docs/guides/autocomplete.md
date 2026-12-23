---
title: Autocomplete and suggestions
description: Search as you type, and suggest spelling corrections with "did you mean".
---

This page covers searching while people type and spelling suggestions ("did you mean"). In Django, an autocomplete view and sift.js add the endpoint and the dropdown. See [Autocomplete in Django](../django/search-pages.md#autocomplete).

## Searching as you type

Mark the fields people type into with `autocomplete=True`, then search them with `sift.Autocomplete`:

```python
import python_sift as sift


class RecipeIndex(sift.Index):
    title = sift.TextField(boost=3, autocomplete=True)
    ingredients = sift.TextField()

    class Meta:
        name = "recipes"


RecipeIndex.search(sift.Autocomplete("lemon ta"))  # finds "Lemon tart"
```

An autocomplete query requires every word. The last word is matched as a prefix, because the visitor may still be typing it.

A results page that updates as people type doesn't need `Autocomplete`. Plain text with `prefix_last=True` matches the last word as a prefix too, and keeps the page's fields and ranking. See [Words that are still being typed](searching.md#words-that-are-still-being-typed).

`Autocomplete` searches the fields declared with `autocomplete=True`. If an index has none, it searches every searchable field. To choose the fields and how each one matches, define an `autocomplete` [search profile](relevance.md#search-profiles).

Each backend runs autocomplete queries its own way:

| Backend | How |
|---|---|
| Elasticsearch, OpenSearch | `search_as_you_type` fields and a `bool_prefix` query |
| Meilisearch | Its built-in prefix matching on the last word |
| Typesense | `prefix: true` on the searched fields |
| Solr | Every word required, the last one as a prefix |
| PostgreSQL | `to_tsquery` with the last word as a prefix |
| SQLite | An FTS5 prefix query |

## "Did you mean"

When a search finds little or nothing, a spelling suggestion can help. `results.suggest()` suggests a correction for the text that was searched:

```python
results = RecipeIndex.search("lemon tatr").execute()
if not results.total:
    suggestion = results.suggest()
    # Suggestion(text="lemon tart", corrections={"tatr": "tart"})
```

sift searches for the correction before suggesting it, and returns it only if that search has a hit. It uses the same fields, matching, filters, selected facet values, language, partition, backend, rewriters and native hooks as the original search. So a visitor who follows the suggestion doesn't end up on another empty page, unless the index changed in the meantime.

Two more things must hold:

- The hit isn't there only because it is pinned, by the search or by a curation.
- Each corrected word is in a document that the search may show, in the fields it searches. A search for any of several words finds a document with one of them. Without this check, the suggestion could reveal a word that only occurs in documents the filters leave out.

Pass `verify=False` to skip that check. The words then come from every searchable field, and the correction may find nothing:

```python
results.suggest(verify=False)
```

To get a suggestion without running the search first, call `suggest()` on a search. It doesn't check the correction unless you pass `verify=True`:

```python
search = RecipeIndex.search()
search.suggest("lemon tatr")
search.suggest("lemon tatr", fields=[RecipeIndex.title], verify=True)
```

With `verify=True`, the correction is searched for as `search.query(text, fields=fields)` would, with the filters and options of `search`.

Each word that isn't in the searched fields is replaced by the closest word that is. Words of up to four letters may be one typo away. Longer words may be two typos away. When several words are equally close, the one found in most documents wins.

`suggest()` returns `None` when nothing needs correcting, when no indexed word is close enough, or when a correction doesn't pass the check. `results.suggest()` also returns `None` for results that were pickled, for example in a cache of your own, because pickling leaves out the search to check with. `verify=False` still works on those.

Looking up a suggestion is an extra request to the engine, and checking it is an extra search. A corrected word that the search's first hit doesn't contain takes one more search. Only ask for a suggestion when a search found little. `sift.SearchParams.to_json()` adds a suggestion itself when a search finds nothing, and so do Django's search views.

The backends find candidate words in different places:

| Backend | Where candidate words come from |
|---|---|
| Elasticsearch, OpenSearch | The term suggester |
| Solr | The terms component. Only words with the same first letter are considered. |
| SQLite | FTS5's vocabulary table. Only words with the same first letter are considered. |
| PostgreSQL | sift checks the vocabulary by default. With `fuzzy` enabled, PostgreSQL uses trigram similarity. |
| Meilisearch, Typesense | Emulated with a typo-tolerant search per word, which shows which words matched |
| Memory | The documents |

## See also

- [Relevance](relevance.md), for search profiles
- [Searching within a facet's values](facets.md#searching-within-a-facets-values)
