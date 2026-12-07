---
title: Memory
description: The in-process backend for tests and prototypes.
---

Keeps documents in the process's memory. Use it for tests and prototypes.

```python
SEARCH_BACKENDS = {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}
```

It has no options. Each configured alias has its own documents. They're gone when the process ends, or when `sift.search_backends.close_all()` is called.

- **Ranking:** a document's score is how often the query's words occur in each searched field, times the field's boost. Predictable for tests, but not a model of any engine's relevance.
- **Text:** words are runs of letters, digits, underscores and combining marks (`python_sift.text.words.WORD`), compared case-insensitively. No stemming, no stopwords.
- **Unsupported:** `Fuzzy`, per-field `language`, custom analyzers, `analyze()`, snapshots.
- **Emulated:** synonyms and stopwords (in the query), search box syntax, more like this, facet value search, hybrid search.
- **Everything else** works exactly, including vectors: every candidate is scored.

In tests, assert membership and order, not scores. To make it refuse what your production engine can't do, give it `behave_like`; see [Testing](../../guides/testing.md#make-the-test-backend-behave-like-production).

## Next

- [Testing your search](../../guides/testing.md)
- [Features per backend](index.md)
