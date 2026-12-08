"""Partitions: one index class stored as an index per language or per
customer; writes reach every partition, a search reads one."""

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError, InvalidSearch
from python_sift.schema import translations


class Shop(sift.Index):
    title = sift.TextField(searchable=True, source="title_{partition}")
    sku = sift.KeywordField(filterable=True)
    note = sift.KeywordField(null=True)

    def prepare_note(self, obj):
        return f"for {self.partition}"

    class Meta:
        name = "partitions_shop"
        partitions = sift.Partitions(("en", "nl"), language=True)

    @classmethod
    def get_documents(cls):
        return [
            {
                "id": 1,
                "sku": "K1",
                "title_en": "Copper kettle",
                "title_nl": "Koperen ketel",
            },
            {"id": 2, "sku": "L1", "title_en": "Garden lamp", "title_nl": "Tuinlamp"},
        ]


def test_each_partition_is_an_index_of_its_own():
    dutch = Shop.in_partition("nl")
    assert dutch._meta.name == "partitions_shop__nl"
    assert dutch.partition == "nl" and issubclass(dutch, Shop)
    assert dutch.get_field("title").language == "nl", "text in its language"
    assert Shop.get_field("title").source == "title_{partition}", (
        "the base is untouched"
    )
    assert Shop.in_partition("nl") is dutch, "made once"
    assert [p.partition for p in Shop.partitions()] == ["en", "nl"]
    with pytest.raises(ConfigurationError, match="no partition 'de'"):
        Shop.in_partition("de")


def test_writes_reach_every_partition_and_searches_read_one():
    indexing.update(Shop)
    dutch = Shop.search().partition("nl").query("koperen").execute()
    assert [hit.doc.title for hit in dutch.hits] == ["Koperen ketel"]
    assert dutch.hits[0].doc.note == "for nl", "prepare methods see the partition"
    assert Shop.search().partition("en").query("koperen").execute().total == 0
    # A language partition follows the search's, or the active, language.
    assert Shop.search().language("nl-BE").query("tuinlamp").execute().total == 1
    with translations.using("nl"):
        assert Shop.search().query("tuinlamp").execute().total == 1
    assert Shop.search().query("kettle").execute().total == 1, "default: the first"
    indexing.delete(Shop, ["1"])
    for part in Shop.partitions():
        assert part.search().filter(Shop.sku == "K1").execute().total == 0
    indexing.clear(Shop)


def test_writing_to_one_partition_leaves_the_others_as_they_are():
    dutch = Shop.in_partition("nl")
    assert dutch.partitions() == [dutch]
    indexing.clear(Shop)
    indexing.rebuild(dutch)
    assert dutch.search().execute().total == 2
    assert Shop.in_partition("en").search().execute().total == 0
    indexing.clear(dutch)
    indexing.update(Shop.in_partition("en"))
    assert dutch.search().execute().total == 0
    assert Shop.in_partition("en").search().execute().total == 2
    indexing.clear(Shop)


def test_a_partitions_results_pickle_as_caches_store_them():
    import pickle

    indexing.update(Shop)
    found = Shop.search().partition("nl").query("koperen").execute()
    again = pickle.loads(pickle.dumps(found))
    assert again.index is Shop.in_partition("nl")
    assert again.hits[0].doc.title == "Koperen ketel"
    indexing.clear(Shop)


def test_customer_partitions_must_be_picked():
    customers = ["acme", "globex"]

    class Catalog(sift.Index):
        name = sift.TextField(searchable=True)

        class Meta:
            name = "partitions_catalog"
            partitions = sift.Partitions(lambda: customers)

        @classmethod
        def get_documents(cls):
            return [{"id": 1, "name": "Widget"}]

    with pytest.raises(InvalidSearch, match="pick one"):
        Catalog.search().query("widget").execute()
    indexing.rebuild(Catalog)
    assert Catalog.search().partition("acme").query("widget").execute().total == 1
    customers.append("initech")  # a new customer: a new partition
    assert [p.partition for p in Catalog.partitions()][-1] == "initech"
    for part in Catalog.partitions():
        backends["default"].setup(part)
    indexing.clear(Catalog)


def test_language_partitions_read_a_locale_by_its_language():
    partitions = sift.Partitions(("en", "pt", "pt-br"), language=True)
    assert partitions.choose("shop", "pt_BR") == "pt-br"
    assert partitions.choose("shop", "pt_PT") == "pt"
    assert partitions.choose("shop", "de") == "en"


def test_translation_partitions_need_languages():
    class Leaflet(sift.Index):
        title = sift.TextField(searchable=True)

        class Meta:
            name = "partitions_leaflet"
            translations = sift.Translations("partitions")

    assert translations.source() is None
    with pytest.raises(ConfigurationError, match="Translations\\(languages="):
        Leaflet._meta.partitions


def test_partition_values_are_safe_in_index_names():
    with pytest.raises(ConfigurationError, match="letters, digits"):
        sift.Partitions(("a b",)).all()


def test_partition_values_can_be_a_list():
    partitions = sift.Partitions(["eu", "us"])
    assert partitions.all() == ("eu", "us")
    assert partitions == sift.Partitions(("eu", "us"))


def test_partition_values_refuse_a_bare_string():
    with pytest.raises(ConfigurationError, match="a list of values"):
        sift.Partitions("eu")


def test_partition_values_from_a_function_refuse_a_bare_string():
    with pytest.raises(ConfigurationError, match="a list of values"):
        sift.Partitions(lambda: "eu").all()
