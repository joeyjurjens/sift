---
title: Writing a backend
description: Connect sift to another search engine.
---

A backend subclasses `sift.BaseBackend`, declares what it supports, and implements a few hooks that talk to the engine. sift's public methods (`execute`, `upsert`, `delete`, rebuilds, caching, embedding) wrap those hooks, so the backend only translates.

```python
import python_sift as sift
from python_sift import Feature, Features


class MyEngineBackend(sift.BaseBackend):
    family = "myengine"  # the key for field options and engine query nodes
    features = Features(
        supported=frozenset(
            {Feature.TEXT_MATCH, Feature.TEXT_PHRASE, Feature.FACET_TERMS}
        ),
        emulated=frozenset({Feature.FACET_SEARCH}),
    )

    def setup(self, index):
        """Create the engine's storage for the index. Must be idempotent."""

    def _execute(self, index, spec):
        """Run a SearchSpec and return sift.Results."""

    def _live_target(self, index):
        """The engine's name for the index: a table's index name, an alias, a collection."""

    def _upsert_into(self, target, index, docs):
        """Write documents to target (the live index or a rebuild's storage)."""

    def _delete_from(self, target, index, ids):
        """Delete documents by id from target."""

    def _clear(self, index):
        """Remove every document of the live index."""
```

Configure it like any other backend, by dotted path:

```python
SEARCH_BACKENDS = {
    "default": {"BACKEND": "myproject.search.MyEngineBackend", "OPTIONS": {...}}
}
```

## The contract

| Member | Purpose |
|---|---|
| `family` | The engine's name: the key field `options` use, and which engine query nodes it accepts |
| `features` | A `Features`: what's native (`supported`), what sift emulates (`emulated`), `write_visibility`, and `limits` |
| `setup(index)` | Create storage. Idempotent. |
| `_execute(index, spec)` | Run a `SearchSpec`, return `Results` |
| `_live_target(index)` | The engine's name for the live index |
| `_upsert_into(target, index, docs)`, `_delete_from(target, index, ids)` | Write to `target`. Each returns a `WriteResult`. |
| `_clear(index)` | Remove every document of the live index |
| `check_document(index, doc)` | Optional: raise `DocumentError` for a document the engine can't store (an id too long, a character it refuses), saying what to change. Every document of a batch is checked before any is written. |
| `_start_rebuild(index)`, `_find_rebuild(index)` | With `Feature.INDEXING_ATOMIC_REBUILD`: start a `Rebuild`, and find a running one's storage |
| `check()` | Health findings, such as whether the engine answers, for `manage.py check --deploy` |

Anything a search needs that `features` doesn't declare raises `UnsupportedFeature` before your code runs.

## Async

Every hook has an async twin (`_aexecute`, `_aupsert_into`, `_adelete_from`, `_aclear`, `_afind_rebuild`, `asetup`). By default each runs the sync hook in a worker thread. Override them where the engine has an async client, and implement `aclose()` to close it.

## Rebuilds

A `Rebuild` names the storage it fills in `target` and implements `upsert`, `promote` and `abort`. While it runs, live writes also go to `target`, so they survive the swap.

Engines that serve an index through an alias can subclass `AliasRebuild` instead, and only implement its storage hooks: `create`, `targets`, `point`, `unpoint` and `drop`. Without atomic rebuilds, the backend gets a rebuild that clears the index on its first batch and writes live.

## Compiling queries

Turn sift's query nodes into the engine's format with a `sift.Compiler` subclass. Mark each method with `@sift.handles(NodeType)`. Other packages can add support for new nodes with `MyCompiler.register(NodeType)`.

The existing backends in `sift/backends/` are the best examples. An engine package splits by stage: values, schema, compiler, planning, results, backend.

## Test it

Run the [conformance suite](../reference/conformance-suite.md) against your backend. It checks the behaviour every backend must share, and skips features your backend doesn't declare.

## Next

- [Conformance suite](../reference/conformance-suite.md)
- [Features per backend](../reference/backends/index.md)
- [Contributing](../contributing.md)
