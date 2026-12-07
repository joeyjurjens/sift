"""Translated fields: every language in one document, read in the search's
language, with the default language as a fallback."""

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError
from python_sift.schema import translations


class Shop(sift.Index):
    title = sift.TextField(
        searchable=True, translate=sift.Translate(languages=("en", "nl"), default="en")
    )
    category = sift.KeywordField(
        filterable=True,
        facetable=True,
        sortable=True,
        translate=sift.Translate(languages=("en", "nl")),
    )
    sku = sift.KeywordField(filterable=True)

    main = sift.Profile(sift.Searched(title, boost=2))

    class Meta:
        name = "translations_shop"


class Product:
    def __init__(self, id, sku, **values):
        self.id, self.sku = id, sku
        for name, value in values.items():
            setattr(self, name, value)


PRODUCTS = [
    Product(
        1,
        "K1",
        title_en="Copper kettle",
        title_nl="Koperen ketel",
        category_en="Kitchen",
        category_nl="Keuken",
    ),
    Product(
        2,
        "L1",
        title_en="Garden lamp",
        title_nl=None,  # no Dutch title yet
        category_en="Garden",
        category_nl="Tuin",
    ),
]


@pytest.fixture
def shop():
    backend = backends["default"]
    backend.setup(Shop)
    backend.upsert(Shop, [Shop.prepare(p) for p in PRODUCTS]).wait()
    return backend


def test_a_field_per_language_read_from_its_columns():
    fields = Shop.get_fields()
    assert {"title_en", "title_nl", "category_en", "category_nl"} <= set(fields)
    assert "title" not in fields, "the declared field isn't stored"
    assert fields["title_nl"].language == "nl"
    translation = Shop.get_field("title").translation
    assert translation is not None and translation.languages == ("en", "nl")
    assert Shop.get_field("sku").translation is None
    doc = Shop.prepare(PRODUCTS[0])
    assert doc.data["title_nl"] == "Koperen ketel"
    assert doc.data["category_en"] == "Kitchen"


def test_searches_read_their_language_and_fall_back(shop):
    dutch = Shop.search().language("nl").query("ketel").execute()
    assert [hit.id for hit in dutch.hits] == ["1"]
    assert dutch.hits[0].doc.title == "Koperen ketel", "named as declared"
    # No Dutch title: found through the default language, shown in it.
    lamp = Shop.search().language("nl").query("lamp").execute()
    assert [hit.doc.title for hit in lamp.hits] == ["Garden lamp"]
    english = Shop.search().language("en").query("ketel").execute()
    assert english.total == 0, "English searches don't read Dutch"


def test_filters_facets_and_sorting_read_the_language(shop):
    search = Shop.search().language("nl-BE")  # a regional code finds its language
    found = search.filter(Shop.category == "Keuken").execute()
    assert [hit.id for hit in found.hits] == ["1"]
    facets = search.facet(Shop.category.terms()).execute().facets
    assert {b.value for b in facets[Shop.category].buckets} == {"Keuken", "Tuin"}
    ordered = search.order_by(Shop.category.asc()).execute()
    assert [hit.id for hit in ordered.hits] == ["1", "2"]  # Keuken < Tuin


def test_the_active_language_applies_when_a_search_names_none(shop):
    with translations.using("nl"):
        assert Shop.search().query("ketel").execute().total == 1
    assert Shop.search().query("ketel").execute().total == 0, "default: English"


def test_translated_fields_need_languages():
    class Bare(sift.Index):
        title = sift.TextField(translate=True)

        class Meta:
            name = "translations_bare"

    with pytest.raises(ConfigurationError, match="no languages are known"):
        Bare.get_fields()


def test_a_function_reads_each_language():
    class Docs(sift.Index):
        body = sift.TextField(
            searchable=True,
            translate=sift.Translate(
                languages=("en", "de"),
                source=lambda obj, language: obj["texts"].get(language),
            ),
        )

        class Meta:
            name = "translations_docs"

    doc = Docs.prepare({"id": 1, "texts": {"en": "Hello", "de": "Hallo"}})
    assert (doc.data["body_en"], doc.data["body_de"]) == ("Hello", "Hallo")
