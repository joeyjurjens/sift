---
title: Writing a backend
description: Connect sift to another search engine by subclassing BaseBackend.
---

A backend connects sift to a search engine. This page describes what a backend must implement, and how to test it.

A backend subclasses `sift.BaseBackend`. It declares which features it supports and implements a few hooks that talk to the engine. sift's public methods, such as `execute()`, `upsert()` and `delete()`, wrap those hooks. They also handle validation, rebuilds, caching and embedding, so the backend only has to translate between sift and the engine.

```python
import python_sift as sift
from python_sift import Feature, Features


class MyEngineBackend(sift.BaseBackend):
    family = "myengine"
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
        """The engine's name for the index, such as an index name, an alias or a collection."""

    def _upsert_into(self, target, index, docs):
        """Write documents to target, the live index or a rebuild's storage."""

    def _delete_from(self, target, index, ids):
        """Delete documents by id from target."""

    def _clear(self, index):
        """Remove every document from the live index."""
```

Configure it like any other backend, by its dotted path:

```python
import python_sift as sift

sift.search_backends.configure(
    {"default": {"BACKEND": "myproject.search.MyEngineBackend", "OPTIONS": {}}}
)
```

The backend reads its options from `self.options`.

## The backend contract

| Member | Required | Purpose |
|---|---|---|
| `family` | Yes | The engine's name. Field `options` use it as their key, and it decides which engine query nodes the backend accepts. |
| `node_families` | No | Other families whose query nodes the backend also accepts, such as those of a sibling engine. |
| `features` | Yes | A `Features` instance. See [Declaring features](#declaring-features). |
| `setup(index)` | Yes | Creates the storage for an index. Must be idempotent. |
| `_execute(index, spec)` | Yes | Runs a `SearchSpec` and returns `Results`. |
| `_live_target(index)` | Yes | Returns the engine's name for the live index. |
| `_upsert_into(target, index, docs)` | Yes | Writes documents to `target`. Returns a `WriteResult`. |
| `_delete_from(target, index, ids)` | Yes | Deletes documents from `target` by id. Returns a `WriteResult`. |
| `_clear(index)` | Yes | Removes every document from the live index. Returns a `WriteResult`. |
| `check_document(index, doc)` | No | Raises `DocumentError` for a document the engine can't store, such as an id that is too long. The message should say what to change. sift checks every document in a batch before it writes any of them. |
| `_start_rebuild(index)` | With atomic rebuilds | Starts a `Rebuild`. See [Rebuilds](#rebuilds). |
| `_find_rebuild(index)` | With atomic rebuilds | Returns the storage that a running rebuild fills, or `None`. |
| `check()` | No | Returns health findings, such as whether the engine answers. Django's `manage.py check --deploy` reports them. |

## Declaring features

`Features` describes what the backend can do:

| Attribute | Meaning |
|---|---|
| `supported` | Features the engine does natively. |
| `emulated` | Features that sift does itself on this backend, usually with extra requests. |
| `write_visibility` | When writes become searchable, a `sift.WriteVisibility`: `IMMEDIATE`, `REFRESH` or `TASK`. Defaults to `IMMEDIATE`. |
| `limits` | A `sift.Limits`. `max_total_hits` is the deepest result reachable by page number, and `max_page_size` the largest page. `max_boost_conditions` is how many different conditions one search can boost by, and `max_boost_values` how many numbers, dates and distances. `None`, the default, means no limit. Searches beyond a limit raise `UnsupportedFeature` before they are sent. |

If a search needs a feature that `features` doesn't declare, sift raises `UnsupportedFeature` before your code runs. Your hooks only receive searches they can handle.

Boosts have three features. Declare `RANKING_BOOST` if the backend takes `boost()` and `boost_distance()`, and `RANKING_BOOST_IF` for `boost_if()` and `boost_exact()`. Declare `RANKING_BOOST_SCORE` if boosts multiply the relevance score, so a strong boost can outweigh a better match. Without it, boosts must only order the hits that match equally well, as on Typesense. `backend.can_boost(index, search.spec)` tells whether a search's boosts are within what the backend declares. Override `check_boosts()` for limits the features can't say.

## Async

Every hook has an async version: `_aexecute`, `_aupsert_into`, `_adelete_from`, `_aclear`, `_afind_rebuild` and `asetup`. By default, each one runs the sync hook in a worker thread.

If the engine has an async client, override the async hooks to use it. Then also implement `aclose()` to close that client.

## Rebuilds

A rebuild fills new storage with every document, then swaps it in for the live index. Backends that support this declare `Feature.INDEXING_ATOMIC_REBUILD` and implement `_start_rebuild()` and `_find_rebuild()`.

`_start_rebuild()` returns a `Rebuild`, from `python_sift.backends.base.writes`. Its `target` attribute names the storage it fills. It implements three methods:

| Method | Does |
|---|---|
| `upsert(docs)` | Writes a batch of documents to the new storage. |
| `promote()` | Swaps the new storage in for the live index. |
| `abort()` | Discards the new storage. |

While a rebuild runs, sift also sends live writes to its `target`, so those writes survive the swap.

Engines that serve an index through an alias can subclass `AliasRebuild` instead. It only needs the storage hooks `create`, `targets`, `point`, `unpoint` and `drop`.

A backend without atomic rebuilds gets a default rebuild. It clears the index when the first batch arrives and then writes to the live index.

## Compiling queries

A backend turns sift's query nodes into the engine's query format. Write a `sift.Compiler` subclass for this, and mark each method with `@sift.handles(NodeType)` for the node type it compiles.

Other packages can add support for new node types to your compiler with `MyCompiler.register(NodeType)`.

The backends in `packages/python-sift/python_sift/backends/` are the best examples. Each engine package is split into modules by stage: `values`, `schema`, `compiler`, `planning`, `results` and `backend`.

## Testing a backend

Run the [conformance suite](conformance-suite.md) against your backend. It tests the behaviour that every backend must share. It skips tests for features your backend doesn't declare.

## See also

- [Features per backend](../reference/backends/index.md)
- [Contributing](../contributing.md)
