---
title: Memory
description: The memory backend keeps documents in the Python process, for tests and prototypes.
---

The memory backend keeps documents in the memory of the Python process. It needs no service, so it suits tests and prototypes.

```python
import python_sift as sift

sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
)
```

## Options

The memory backend has no options of its own. Like every backend, it accepts [`behave_like`](../configuration.md#behave_like).

## Storage

Each configured alias has its own documents. The documents are lost when the process ends, or when `sift.search_backends.close_all()` is called.

## Text matching and ranking

A word is a run of letters, digits, underscores and combining marks, as defined by `python_sift.text.words.WORD`. Words are compared without regard to case.

Set `TextField(language="nl")` to match Dutch word forms: "katten" finds "kat". For each [supported language](../../guides/fields.md#text-fields), sift uses Snowball in Python. It keeps stems alongside the original words, so indexing takes more memory. Rebuild after changing a field's language. Fields without a known language match words as written. A language doesn't add a stopword list.

`Match`, `Phrase` and the complete words in `Autocomplete` use stems. Prefixes, `Fuzzy` and spelling suggestions use the original words. `Match(prefix_last=True)` tries the last word both ways. Highlights show the original text.

A document's score is the number of times the query's words occur in each searched field, multiplied by the field's boost. The score is predictable, which helps in tests. It isn't a model of any engine's relevance, so tests should assert which documents match and in what order, not scores.

## Native, emulated and unsupported features

| State | Features |
|---|---|
| Emulated | Per-field `language` and stemming, synonyms and stopwords (applied to the query), search box syntax, more like this, facet value search, hybrid search |
| [Snapshots](../../guides/searching.md#snapshots) | Keeps up to 10,000 ordered hits in memory |
| Unsupported | Custom analyzers, `analyze()`, `native()` hooks |
| Native | Everything else, including `Fuzzy` with [typo rules](../../guides/searching.md#typo-rules) (typos counted exactly) and vector search. Vector search is exact: every candidate is scored. |

The memory backend has no engine request for a `native()` hook to edit. A search with a hook raises `UnsupportedFeature` rather than run without it. This also holds with `behave_like`, because the memory backend can't run the other engine's hook.

## Using it in tests

To make the memory backend refuse what your production engine can't do, set `behave_like`. See [Testing your search](../../guides/testing.md#make-the-test-backend-behave-like-production).

## See also

- [Testing your search](../../guides/testing.md)
- [Features per backend](index.md)
