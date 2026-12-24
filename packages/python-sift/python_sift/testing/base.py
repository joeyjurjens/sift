"""What every conformance test shares: the backend under test, and the
documents it holds."""

import asyncio
from collections.abc import Awaitable, Iterator, Mapping, Sequence

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.query.search import Search
from python_sift.schema.index import Index
from python_sift.testing.documents import (
    EVENTS,
    PLACES,
    PRODUCTS,
    TITLED,
    TRICKY,
    ConformanceEventIndex,
    ConformancePlaceIndex,
    ConformanceProductIndex,
    ConformanceTitledIndex,
    ConformanceTrickyIndex,
)


def run_async[T](backend: BaseBackend, work: Awaitable[T]) -> T:
    """Keep the loop alive until the backend has closed its async clients."""

    async def run() -> T:
        try:
            return await work
        finally:
            await backend.aclose()

    return asyncio.run(run())


def ids[I: Index](search: Search[I]) -> list[str]:
    return [hit.id for hit in search.execute()]


async def aids[I: Index](search: Search[I]) -> list[str]:
    """``ids`` from async code: database backends refuse sync calls there."""
    return [hit.id for hit in await search.aexecute()]


def requires(backend: BaseBackend, *features: Feature, native: bool = False) -> None:
    """Skip unless ``backend`` has ``features``; with ``native``, only when
    the engine does them itself rather than sift emulating them."""

    def has(feature: Feature) -> bool:
        if native:
            return backend.features.support(feature) is Support.NATIVE
        return backend.features.has(feature)

    missing = [feature for feature in features if not has(feature)]
    if missing:
        how = "natively " if native else ""
        pytest.skip(f"{backend.alias} doesn't {how}support {', '.join(missing)}")


class Loaded:
    """The documents a test class has loaded, so the tests that only read
    them share one load instead of writing them again each time.

    Before each test the index is checked to still hold exactly its
    documents' ids (a backend may lose its storage between tests, as the
    memory backend does); a test that writes marks the index changed, and
    the next test that reads it loads it again.
    """

    def __init__(self) -> None:
        self._unchanged: set[type[Index]] = set()

    def ensure[I: Index](
        self, backend: BaseBackend, index: type[I], rows: Sequence[Mapping[str, object]]
    ) -> Search[I]:
        backend.setup(index)
        search = index.search().using(backend.alias)
        if index in self._unchanged:
            everything = search.page(1, size=len(rows) + 1)
            if sorted(ids(everything)) == sorted(str(row["id"]) for row in rows):
                return search
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(rows)).wait()
        self._unchanged.add(index)
        return search

    def changed(self, index: type[Index]) -> None:
        self._unchanged.discard(index)


class ConformanceBase:
    """Subclasses override ``alias`` to name a configured backend.

    Tests that write to the places or tricky index ask for ``changes_places``
    or ``changes_tricky`` (``@pytest.mark.usefixtures``), so the next test
    reads the documents as loaded.
    """

    @pytest.fixture
    def alias(self) -> str:
        raise NotImplementedError("Override the `alias` fixture with a backend alias.")

    @pytest.fixture
    def backend(self, alias: str) -> BaseBackend:
        return backends[alias]

    @pytest.fixture(scope="class")
    @classmethod
    def loaded(cls) -> Loaded:
        return Loaded()

    @pytest.fixture(autouse=True)
    def places(self, backend: BaseBackend, loaded: Loaded) -> None:
        loaded.ensure(backend, ConformancePlaceIndex, PLACES)

    @pytest.fixture
    def changes_places(self, loaded: Loaded) -> Iterator[None]:
        yield
        loaded.changed(ConformancePlaceIndex)

    @pytest.fixture
    def search(self, alias: str) -> Search[ConformancePlaceIndex]:
        return ConformancePlaceIndex.search().using(alias)

    @pytest.fixture
    def products(
        self, backend: BaseBackend, loaded: Loaded
    ) -> Search[ConformanceProductIndex]:
        return loaded.ensure(backend, ConformanceProductIndex, PRODUCTS)

    @pytest.fixture
    def titled(
        self, backend: BaseBackend, loaded: Loaded
    ) -> Search[ConformanceTitledIndex]:
        return loaded.ensure(backend, ConformanceTitledIndex, TITLED)

    @pytest.fixture
    def events(
        self, backend: BaseBackend, loaded: Loaded
    ) -> Search[ConformanceEventIndex]:
        return loaded.ensure(backend, ConformanceEventIndex, EVENTS)

    @pytest.fixture
    def tricky(
        self, backend: BaseBackend, loaded: Loaded
    ) -> Search[ConformanceTrickyIndex]:
        rows = [
            {"id": doc_id, "title": value, "label": value}
            for doc_id, value in TRICKY.items()
        ]
        search = loaded.ensure(backend, ConformanceTrickyIndex, rows)
        return search.page(1, size=len(TRICKY) + 10)

    @pytest.fixture
    def changes_tricky(self, loaded: Loaded) -> Iterator[None]:
        yield
        loaded.changed(ConformanceTrickyIndex)
