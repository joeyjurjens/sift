---
title: Conformance suite
description: The shared test suite every backend must pass.
---

`python_sift.testing.BackendConformance` is a pytest suite of the behaviour every backend must share. sift runs it against each of its backends. Run it against your own:

```python
# tests/test_my_backend.py
import pytest
import python_sift as sift
from python_sift.testing import BackendConformance


@pytest.fixture(autouse=True, scope="module")
def configured():
    sift.search_backends.configure(
        {"my_backend": {"BACKEND": "myproject.search.MyEngineBackend", "OPTIONS": {}}}
    )
    yield
    sift.search_backends.close_all()


class TestMyBackend(BackendConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```

Install it with `python-sift[testing]`.

- **Optional features** are skipped when the backend doesn't declare them. `test_undeclared_features_raise` checks that the backend then refuses them with `UnsupportedFeature`.
- **Assertions** stick to what users can rely on everywhere: membership, order and counts, never exact scores.
- **Fixtures:** `backend` is the configured backend, and `search` a search over the suite's sample index of holiday rentals (`python_sift.testing.PLACES` in `ConformancePlaceIndex`).
- **Documents are loaded once per test class** and shared by the tests that only read them. Before each test the suite checks that the index still holds exactly its documents, and loads them again if not. A test of your own that changes a document in place marks it with `@pytest.mark.usefixtures("changes_places")` (or `changes_tricky` for the tricky-values index), so the next test reads the documents as loaded.
- **By concern:** `BackendConformance` combines one mixin per concern: `SearchingConformance`, `TextConformance`, `FilterConformance`, `GeoConformance`, `FacetConformance`, `RankingConformance`, `SortingPagingConformance`, `NestedConformance`, `VectorConformance`, `ConfiguredConformance`, `LanguageConformance`, `IndexingConformance` and `TrickyConformance`, all importable from `python_sift.testing`. While you build a backend, run some of them:

```python
import pytest
from python_sift.testing import FilterConformance, TextConformance


class TestMyBackendSoFar(TextConformance, FilterConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```

## Running sift's own suite

The suite runs against real engines, started in containers by testcontainers (Docker or Podman). See [Contributing](../contributing.md#development).

```bash
cd packages/python-sift
uv run pytest
```

To use services you already run, set `SIFT_TEST_<SERVICE>_URL` for `POSTGRES`, `ELASTICSEARCH`, `OPENSEARCH`, `MEILISEARCH`, `TYPESENSE` or `SOLR`. `SIFT_TEST_ENGINE_EMBEDDING=1` also runs the engine-embedding tests on Meilisearch, Typesense and OpenSearch; they download small models, so they're off by default.

## Next

- [Writing a backend](../guides/writing-a-backend.md)
- [Testing your search](../guides/testing.md)
