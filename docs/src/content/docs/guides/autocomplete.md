---
title: Autocomplete and suggestions
description: Search as you type, an autocomplete endpoint for Django, "did you mean" and suggested searches.
---

This page covers searching while people type, spelling suggestions ("did you mean"), and the autocomplete endpoint and suggested searches that django-sift adds.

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

A suggestion costs one extra request, so only ask for one when a search found little. Django's search views and `sift.SearchParams.to_json()` add a suggestion themselves when a search finds nothing. Django templates get it as `suggestion`.

The backends find candidate words in different places:

| Backend | Where candidate words come from |
|---|---|
| Elasticsearch, OpenSearch | The term suggester |
| Solr | The terms component. Only words with the same first letter are considered. |
| SQLite | FTS5's vocabulary table. Only words with the same first letter are considered. |
| PostgreSQL | Trigram similarity. This needs the `fuzzy` option. It reads documents, so only use it for searches that found little. |
| Meilisearch, Typesense | Emulated with a typo-tolerant search per word, which shows which words matched |
| Memory | The documents |

## An autocomplete endpoint (Django)

django-sift has a view that returns suggestions as JSON for a search box:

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
urlpatterns = [
    path("autocomplete/", RecipeAutocomplete.as_view(), name="recipe-autocomplete"),
]
```

A request to `/autocomplete/?q=lemon ta` returns:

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
| `document_fields` | `()` | Extra document fields to include with each suggestion |
| `min_length` | `2` | Shorter queries return no suggestions |
| `max_length` | `100` | Longer queries get a 400 response |
| `limit` | `10` | The most suggestions returned |
| `searches` | `5` | How many suggested searches to add. `0` leaves them out. |
| `searches_timeout` | `60` | How many seconds suggested searches are cached |
| `query_param` | `"q"` | The query parameter |

Limit what each user can see in `get_base_search()`, the same way as on the search page. See [Security](security.md#scope-searches-per-user).

To render the dropdown, use the [`autocomplete()` function of sift.js](sift-js.md#autocomplete). `QueryField(autocomplete_url=reverse_lazy("recipe-autocomplete"))` adds the endpoint's URL to the search box as `data-autocomplete-url`.

## Suggested searches

The autocomplete endpoint can also suggest whole searches. These appear under `searches` in the JSON, and `searches` on the view sets how many (5 by default, `0` for none).

Admins add suggested searches, such as the name of a campaign, in the Django admin under **Suggested searches**. Each one is offered to visitors who type its start. An admin can also hide a search so it's never suggested.

With the [analytics app](analytics.md) installed, searches other visitors made are suggested too, after the admin's own. Search text can be personal, so a search is only suggested once at least `suggest_min_visitors` different visitors (10 by default) made it within the retention period, and only if it mostly found something. See [Suggested searches](analytics.md#suggested-searches) in the analytics guide. The **Insights** section of the search console then lists the suggested searches, and you can hide or add them there as well.

## See also

- [sift.js](sift-js.md), for the autocomplete dropdown
- [Relevance](relevance.md), for search profiles
- [Searching within a facet's values](facets.md#searching-within-a-facets-values)
