"""The languages docs' example, run: an in-house i18n package with a column
per language registers its translation source, and an index that names no
language stores and searches every language."""

from django.utils import translation

import pytest

import django_sift as sift
from python_sift import indexing
from python_sift.schema import translations
from tests.i18napp.models import Gadget

pytestmark = pytest.mark.django_db

TRANSLATED: dict[type, tuple[str, ...]] = {
    Gadget: ("title", "category")
}  # the package's registry


class ShopI18nSource:
    def languages(self):
        return ["en", "nl", "de"]

    def default_language(self):
        return "en"

    def active_language(self):
        return translation.get_language()

    def translated_fields(self, cls):
        return TRANSLATED.get(cls, ())

    def value(self, obj, name, language):
        return getattr(obj, f"{name}_{language}", None)


class GadgetIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)
    category = sift.KeywordField(filterable=True, facetable=True)
    sku = sift.KeywordField(filterable=True)

    class Meta:
        model = Gadget
        name = "example_gadgets"


@pytest.fixture(autouse=True)
def source():
    before = translations.source()
    translations.register(ShopI18nSource())
    yield
    translations.register(before)


def test_the_index_stores_every_language_without_naming_one():
    assert list(GadgetIndex.get_fields()) == [
        "title_en",
        "title_nl",
        "title_de",
        "category_en",
        "category_nl",
        "category_de",
        "sku",
    ]
    gadget = Gadget(
        id=1,
        sku="K1",
        title_en="Copper kettle",
        title_nl="Koperen ketel",
        category_en="Kitchen",
        category_nl="Keuken",
    )
    assert GadgetIndex.prepare(gadget).data == {
        "title_en": "Copper kettle",
        "title_nl": "Koperen ketel",
        "title_de": "",
        "category_en": "Kitchen",
        "category_nl": "Keuken",
        "category_de": "",
        "sku": "K1",
    }


def test_searches_read_the_requests_language_and_fall_back():
    kettle = Gadget.objects.create(
        sku="K1",
        title_en="Copper kettle",
        title_nl="Koperen ketel",
        category_en="Kitchen",
        category_nl="Keuken",
    )
    lamp = Gadget.objects.create(  # no Dutch title
        sku="L1", title_en="Garden lamp", category_en="Garden", category_nl="Tuin"
    )
    indexing.update(GadgetIndex, [kettle, lamp])
    with translation.override("nl"):
        found = GadgetIndex.search().query("ketel").execute()
        assert found.hits[0].doc.title == "Koperen ketel"
        lamps = GadgetIndex.search().query("lamp").execute()
        assert [hit.doc.title for hit in lamps] == ["Garden lamp"], "English fallback"
        kitchen = GadgetIndex.search().filter(GadgetIndex.category == "Keuken")
        assert kitchen.execute().total == 1, "filters read category_nl"
        facets = kitchen.facet(GadgetIndex.category.terms()).execute().facets
        assert {b.value for b in facets[GadgetIndex.category].buckets} == {"Keuken"}
    assert GadgetIndex.search().language("de").query("ketel").execute().total == 0
    indexing.clear(GadgetIndex)
