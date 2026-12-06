# Writing a backend

A backend subclasses `sift.BaseBackend` and implements a small contract:

| Method | Purpose |
|---|---|
| `features` | A `Features` declaring what it supports |
| `setup(index)` | Create storage; idempotent |
| `_execute(index, spec)` | Run a `SearchSpec` and return `Results` |
| `_upsert(index, docs)`, `_delete(index, ids)`, `_clear(index)` | Writes, each returning a `WriteResult` |
| `_start_rebuild(index)` | Optional, with `Feature.ATOMIC_REBUILD` |
| `check()` | Health findings (such as whether the engine answers) for `manage.py check --deploy` |

Query nodes are turned into the engine's format by `Compiler` subclasses, whose methods are marked `@handles(NodeType)`. Third parties can add support for new nodes with `SomeCompiler.register(NodeType)`.

Every backend should pass the shared test suite:

```python
from sift.testing import BackendConformance


class TestMyBackend(BackendConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```

