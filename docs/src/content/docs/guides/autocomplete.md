---
title: Autocomplete and suggestions
description: Search as you type, an autocomplete endpoint, "did you mean" and suggested searches.
---

Mark the fields people type into, then search them with `sift.Autocomplete`:

```python
class RecipeIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    ingredients = sift.TextField()

    class Meta:
        model = Recipe


RecipeIndex.search(sift.Autocomplete("lemon ta"))  # finds "Lemon tart"
```

`Autocomplete` requires every word and treats the last one as a prefix. It reads the fields declared `autocomplete=True`, or every searchable field if there are none. To control exactly which fields and how, define an `autocomplete` [search profile](relevance.md#search-profiles).

How each engine runs it:

| Backend | How |
|---|---|
| Elasticsearch, OpenSearch | `search_as_you_type` fields, `bool_prefix` query |
| Meilisearch | Its built-in prefix matching on the last word |
| Typesense | `prefix: true` on the searched fields |
| Solr | Every word required, the last as a prefix |
| PostgreSQL | `to_tsquery` with the last word as a prefix |
| SQLite | FTS5 prefix query |

## An autocomplete endpoint (Django)

```python
# views.py
from django_sift.views import AutocompleteView


class RecipeAutocomplete(AutocompleteView):
    index = RecipeIndex
    label_field = RecipeIndex.title
    document_fields = ["cuisine"]  # optional extra fields per suggestion
```

```python
# urls.py
(path("autocomplete/", RecipeAutocomplete.as_view(), name="recipe-autocomplete"),)
```

`GET /autocomplete/?q=lemon ta` returns:

```json
{
  "results": [
    {"id": "7", "label": "Lemon tart", "highlighted": "<mark>Lemon</mark> <mark>ta</mark>rt", "document": {"cuisine": "french"}}
  ],
  "searches": [
    {"query": "lemon tart recipe", "highlighted": "<mark>lemon ta</mark>rt recipe"}
  ]
}
```

| Attribute | Default | Meaning |
|---|---|---|
| `index` | | The index to search |
| `label_field` | | The field shown as each suggestion's label |
| `document_fields` | `()` | Extra document fields per suggestion |
| `min_length` | `2` | Shorter queries return no suggestions |
| `max_length` | `100` | Longer queries are a 400 |
| `limit` | `10` | The most suggestions returned |
| `searches` | `5` | How many suggested searches to add; `0` leaves them out |
| `searches_timeout` | `60` | Seconds suggested searches are cached |
| `query_param` | `"q"` | The query parameter |

Scope suggestions per user the same way as the search page, in `get_base_search()`. See [Security](security.md#scope-searches-per-user).

To render the dropdown, use [`sift.js`'s `autocomplete()`](sift-js.md#autocomplete). `QueryField(autocomplete_url=reverse_lazy("recipe-autocomplete"))` puts the URL on the search box as `data-autocomplete-url`.

## Suggested searches

With [analytics](analytics.md) on, the autocomplete also offers searches other visitors made (`searches` in the JSON). A search is only offered once it's been made at least `suggest_min_searches` times (5) and mostly found something, since search text can be personal. In the search console, **Insights** lists them: hide one, or add your own, such as a campaign name.

## "Did you mean"

When a search finds little, ask for a spelling suggestion:

```python
results = RecipeIndex.search("lemon tatr").execute()
if not results.total:
    suggestion = results.suggest()
    # Suggestion(text="lemon tart", corrections={"tatr": "tart"})

RecipeIndex.search().suggest("lemon tatr")  # without searching first
```

Each word that isn't in the index becomes the closest indexed word: at most 1 typo for words up to 4 letters, 2 for longer ones. Ties go to the word found in most documents. `None` means nothing needs correcting, or nothing is close enough.

A suggestion is one extra request, so ask only when a search found little. Django's search views and `sift.SearchParams.to_json()` add it by themselves when nothing is found; templates get it as `suggestion`.

| Backend | Where candidate words come from |
|---|---|
| Elasticsearch, OpenSearch | The term suggester |
| Solr | The terms component; only words with the same first letter |
| SQLite | FTS5's vocabulary table; only words with the same first letter |
| PostgreSQL | Trigram similarity. Needs the `fuzzy` option. It reads documents, so keep it for searches that found little. |
| Meilisearch, Typesense | Emulated: a typo-tolerant search per word, reading which words matched |
| Memory | The documents |

## Next

- [sift.js](sift-js.md): the autocomplete dropdown
- [Relevance](relevance.md): search profiles
- [Facets](facets.md#searching-within-a-facets-values): searching within a facet's values
