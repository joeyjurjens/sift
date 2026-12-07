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

To get a suggestion without running the search first, call `suggest()` on a search:

```python
RecipeIndex.search().suggest("lemon tatr")
```

Each word that isn't in the index is replaced by the closest word that is. Words of up to four letters may be one typo away. Longer words may be two typos away. When several words are equally close, the one found in most documents wins.

`suggest()` returns `None` when nothing needs correcting, or when no indexed word is close enough.

A suggestion costs one extra request, so only ask for one when a search found little. `sift.SearchParams.to_json()` adds a suggestion itself when a search finds nothing, and so do Django's search views.

The backends find candidate words in different places:

| Backend | Where candidate words come from |
|---|---|
| Elasticsearch, OpenSearch | The term suggester |
| Solr | The terms component. Only words with the same first letter are considered. |
| SQLite | FTS5's vocabulary table. Only words with the same first letter are considered. |
| PostgreSQL | Trigram similarity. This needs the `fuzzy` option. It reads documents, so only use it for searches that found little. |
| Meilisearch, Typesense | Emulated with a typo-tolerant search per word, which shows which words matched |
| Memory | The documents |

## See also

- [Relevance](relevance.md), for search profiles
- [Searching within a facet's values](facets.md#searching-within-a-facets-values)
