# Memory

Keeps documents in the process's memory. It's for tests and prototypes, and it's the reference implementation: it supports everything, simply.

```python
{"BACKEND": "sift.backends.memory.MemoryBackend"}
```

No options. Each configured alias has its own documents. They're gone when the process ends, or when `search_backends.close_all()` is called, which test suites do between tests.

**Ranking:** a document's score is the number of times the query's words occur in each searched field, times the field's boost. That's predictable for tests, but not a model of any engine's relevance.

**Text:**
- words are runs of letters, digits, underscores and combining marks (`sift.text.words.WORD`), compared case-insensitively;
- there's no stemming and no stopwords;
- `Fuzzy` is unsupported.

**Everything else** works exactly, including vectors: every candidate is scored.

In tests, compare membership and order, not exact scores; the shared backend suite (`sift.testing.BackendConformance`) does the same, so results carry over to the real backends.
