"""Translations, partitions and dimensions."""

from collections.abc import Iterator
from typing import Any

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.schema import dimensions
from python_sift.testing.base import ConformanceBase, Loaded, requires
from python_sift.testing.documents import (
    TRANSLATED,
    ConformancePartitionedIndex,
    ConformancePricedIndex,
    ConformanceTranslatedIndex,
)


class _GroupPrices:
    def keys(self) -> list[str]:
        return ["retail", "wholesale"]

    def default_key(self) -> str:
        return "retail"

    def varying_fields(self, cls: type) -> tuple[str, ...]:
        return ()

    def value(self, obj: Any, name: str, key: str) -> Any:
        return obj["prices"].get(key)


class LanguageConformance(ConformanceBase):
    @pytest.fixture
    def group_prices(self) -> Iterator[None]:
        dimensions.register("customer_group", _GroupPrices())
        yield
        dimensions.register("customer_group", None)

    def test_translated_fields_are_read_in_the_searchs_language(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        """Translated fields are read in the search's language: Dutch text,
        filters and facets read the Dutch fields, and a product without a
        Dutch title is found and shown through the English one."""
        requires(backend, Feature.TEXT_MATCH, Feature.FACET_TERMS)
        index = ConformanceTranslatedIndex
        search = loaded.ensure(backend, index, TRANSLATED)
        dutch = search.language("nl")
        # "koperen": no English word near it, even on typo-tolerant engines.
        found = dutch.query("koperen").execute()
        assert [hit.id for hit in found] == ["kettle"]
        assert found.hits[0].doc.title == "Koperen ketel"
        lamp = dutch.query("lamp").execute()
        assert [hit.doc.title for hit in lamp] == ["Garden lamp"]
        assert search.language("en").query("koperen").execute().total == 0
        kitchen = dutch.filter(index.category == "Keuken").execute()
        assert [hit.id for hit in kitchen] == ["kettle"]
        facets = dutch.facet(index.category.terms()).execute().facets
        assert {b.value for b in facets[index.category].buckets} == {"Keuken", "Tuin"}

    def test_each_partition_stores_and_searches_its_own_documents(
        self, backend: BaseBackend, alias: str, loaded: Loaded
    ) -> None:
        """A partitioned index is an index per partition: each stores its
        own documents, under a name of its own, and searches read one."""
        requires(backend, Feature.TEXT_MATCH)
        index = ConformancePartitionedIndex
        rows = [
            {"id": "kettle", "title_en": "Copper kettle", "title_nl": "Koperen ketel"}
        ]
        for part in index.partitions():
            loaded.ensure(backend, part, rows)
        search = index.search().using(alias)
        dutch = search.partition("nl").query("koperen").execute()
        assert [hit.doc.title for hit in dutch] == ["Koperen ketel"]
        assert search.partition("en").query("koperen").execute().total == 0
        assert search.language("nl").query("koperen").execute().total == 1

    @pytest.mark.usefixtures("group_prices")
    def test_dimensions_read_a_value_per_key_or_the_default(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        """A value per customer group: each group's price filters and sorts,
        a group without its own price has the default's."""
        index = ConformancePricedIndex
        rows: list[dict[str, object]] = [
            {
                "id": "kettle",
                "name": "Kettle",
                "prices": {"retail": 40, "wholesale": 30},
            },
            {"id": "lamp", "name": "Lamp", "prices": {"retail": 25}},
        ]
        search = loaded.ensure(backend, index, rows)
        wholesale = search.for_keys(customer_group="wholesale")
        cheap = wholesale.filter(index.price < 28).execute()
        assert [hit.id for hit in cheap] == ["lamp"]
        ordered = wholesale.order_by(index.price.desc()).execute()
        assert [hit.id for hit in ordered] == ["kettle", "lamp"]
        assert ordered.hits[0].doc.price == 30
        retail = search.filter(index.price < 28).execute()
        assert [hit.id for hit in retail] == ["lamp"]
