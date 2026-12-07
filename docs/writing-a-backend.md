# Writing a backend

A backend subclasses `sift.BaseBackend` and implements a small contract:

| Method | Purpose |
|---|---|
| `features` | A `Features` declaring what it supports |
| `setup(index)` | Create storage; idempotent |
| `_execute(index, spec)` | Run a `SearchSpec` and return `Results` |
| `_live_target(index)` | The engine's name for the index (a table's index name, an alias, a collection) |
| `_upsert_into(target, index, docs)`, `_delete_from(target, index, ids)` | Write to `target`: the live index, or a rebuild's storage. Each returns a `WriteResult` |
| `_clear(index)` | Remove every document of the live index |
| `check_document(index, doc)` | Optional: raise `DocumentError` for a document the engine can't store (an id too long, a character it refuses), saying what to change. Every document of a batch is checked before any is written |
| `_start_rebuild(index)`, `_find_rebuild(index)` | With `Feature.INDEXING_ATOMIC_REBUILD`: start a `Rebuild`, and find a running one's storage in the engine |
| `check()` | Health findings (such as whether the engine answers) for `manage.py check --deploy` |

The public methods (`upsert`, `delete`, `clear`, `start_rebuild`, `execute`, and their async twins `aupsert`, ..., `aexecute`) validate, cache, embed and follow running rebuilds around these hooks, so a backend only talks to its engine.

**Async.** Every hook has an async twin (`_aexecute`, `_aupsert_into`, `_adelete_from`, `_aclear`, `_afind_rebuild`, `asetup`) that runs the sync one through `run_blocking()`: in a worker thread unless the backend says otherwise. Override them where the engine has an async client, and `aclose()` to close it.

**Rebuilds.** A `Rebuild` names the storage it fills in `target` and implements `upsert`, `promote` and `abort`. While it runs, live writes also go to `target` (through `_upsert_into`), so they survive the swap. Engines that serve an index through an alias subclass `AliasRebuild` instead and only implement its storage hooks: `create`, `targets`, `point`, `unpoint` and `drop`. The backend notes running rebuilds itself and refuses to start a second one while another's marker exists (unless `force=True`). Backends without atomic rebuilds get one that clears the index on its first batch and writes live.

Query nodes are turned into the engine's format by `Compiler` subclasses, whose methods are marked `@handles(NodeType)`. Third parties can add support for new nodes with `SomeCompiler.register(NodeType)`.

Every backend should pass the shared test suite:

```python
from sift.testing import BackendConformance


class TestMyBackend(BackendConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```
