---
title: Conformance suite
description: The shared pytest suite that every sift backend must pass.
---

`python_sift.testing.BackendConformance` is a pytest suite that tests the behaviour every backend must share. sift runs it against each of its own backends. You can run it against a backend you write.

The suite is part of the `testing` extra:

```bash
pip install "python-sift[testing]"
```

## Running the suite against a backend

Configure your backend under an alias, subclass `BackendConformance`, and return the alias from an `alias` fixture:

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

Tests of optional features are skipped when the backend doesn't declare those features. `test_undeclared_features_raise` then checks that the backend refuses them with `UnsupportedFeature`.

The assertions only rely on what holds on every engine: which documents match, their order and their counts. They never check exact scores.

## Running part of the suite

`BackendConformance` combines one mixin per concern. Each mixin can be imported from `python_sift.testing`:

| Mixin | Tests |
|---|---|
| `SearchingConformance` | Basic searches, returned documents, collapsing, async searches, and refusing undeclared features |
| `TextConformance` | Text matching, phrases, search box syntax, synonyms and stopwords |
| `FilterConformance` | Filters |
| `GeoConformance` | Geo filters and sorting by distance |
| `FacetConformance` | Facets and facet value search |
| `RankingConformance` | Pinned results and boosts |
| `SortingPagingConformance` | Sorting, paging and cursors |
| `NestedConformance` | Object and nested fields |
| `VectorConformance` | Vector, hybrid and engine-embedded search |
| `ConfiguredConformance` | Configuration layered over an index: changed and added fields, value groups, variants |
| `LanguageConformance` | Translated fields, partitions and dimensions |
| `IndexingConformance` | Writes, rebuilds and their visibility |
| `TrickyConformance` | Unusual ids and values |

While you build a backend, you can run only some of them:

```python
import pytest
from python_sift.testing import FilterConformance, TextConformance


class TestMyBackendSoFar(TextConformance, FilterConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```

## Fixtures and sample data

| Fixture | Value |
|---|---|
| `alias` | The backend's alias. You provide this fixture. |
| `backend` | The configured backend. |
| `search` | A search over the suite's sample index, `ConformancePlaceIndex`, which holds holiday rentals from `python_sift.testing.PLACES`. |

The suite loads the documents once per test class, and the tests that only read them share them. Before each test, it checks that the index still holds exactly those documents, and loads them again if it doesn't.

If you add a test that changes a document in place, mark it with `@pytest.mark.usefixtures("changes_places")`. The next test then reads the documents as they were loaded. For the tricky-values index, use `changes_tricky`.

## Running sift's own suite

sift's suite runs against real engines. testcontainers starts them in containers, with Docker or Podman. See [Contributing](../contributing.md#development) for the full setup.

```bash
cd packages/python-sift
uv run pytest
```

To use services that are already running, set `SIFT_TEST_<SERVICE>_URL`, where `<SERVICE>` is `POSTGRES`, `ELASTICSEARCH`, `OPENSEARCH`, `MEILISEARCH`, `TYPESENSE` or `SOLR`.

The tests of embedding in the engine, on Meilisearch, Typesense and OpenSearch, are off by default because they download small models. Set `SIFT_TEST_ENGINE_EMBEDDING=1` to run them.

## See also

- [Writing a backend](../guides/writing-a-backend.md)
- [Testing your search](../guides/testing.md)
