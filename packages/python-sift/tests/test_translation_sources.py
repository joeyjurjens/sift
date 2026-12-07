"""Translation sources: the project's i18n package says which attributes
are translated and into which languages, and indexes follow without naming
a language."""

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.schema import translations


class Product:
    def __init__(self, id, sku, **values):
        self.id, self.sku = id, sku
        self.__dict__.update(values)


class Brochure:
    def __init__(self, id, title, locale):
        self.id, self.title, self.locale = id, title, locale


class Shop(sift.Index):
    title = sift.TextField(searchable=True)
    sku = sift.KeywordField(filterable=True)
    internal = sift.TextField(null=True, translate=False)

    class Meta:
        name = "sources_shop"

    @classmethod
    def translated_class(cls):
        return Product

    @classmethod
    def get_documents(cls):
        return [
            Product(
                1,
                "K1",
                title_en="Copper kettle",
                title_nl="Koperen ketel",
                internal_en="x",
            ),
        ]


class Locales(translations.Columns):
    """One object per language, as Wagtail keeps pages."""

    def language_of(self, obj):
        return getattr(obj, "locale", None)

    def has_object_languages(self, cls):
        return cls is Brochure


@pytest.fixture
def source():
    found = translations.Columns(("en", "nl"), fields={Product: ("title", "internal")})
    translations.register(found)
    yield found
    translations.register(None)


def test_the_source_decides_what_is_translated(source):
    fields = Shop.get_fields()
    assert {"title_en", "title_nl"} <= set(fields) and "title" not in fields
    assert "internal" in fields, "translate=False wins over the source"
    assert fields["title_nl"].language == "nl"
    indexing.update(Shop)
    found = Shop.search().language("nl").query("koperen").execute()
    assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    indexing.clear(Shop)


def test_without_a_source_nothing_changes():
    translations.register(None)
    assert "title" in Shop.get_fields()


def test_an_index_can_turn_translations_off(source):
    class Plain(sift.Index):
        title = sift.TextField(searchable=True)

        class Meta:
            name = "sources_plain"
            translations = None

        @classmethod
        def translated_class(cls):
            return Product

    assert "title" in Plain.get_fields()


def test_an_index_per_language_from_the_source(source):
    class PerLanguage(sift.Index):
        title = sift.TextField(searchable=True)
        sku = sift.KeywordField(filterable=True)

        class Meta:
            name = "sources_per_language"
            translations = sift.Translations("partitions")

        @classmethod
        def translated_class(cls):
            return Product

        get_documents = Shop.get_documents

    assert [p.partition for p in PerLanguage.partitions()] == ["en", "nl"]
    dutch = PerLanguage.in_partition("nl")
    assert "title" in dutch.get_fields() and dutch.get_field("title").language == "nl"
    indexing.update(PerLanguage)
    with translations.using("nl"):
        found = PerLanguage.search().query("koperen").execute()
    assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    indexing.clear(PerLanguage)


def test_objects_with_one_language_each():
    translations.register(Locales(("en", "nl")))

    class Brochures(sift.Index):
        title = sift.TextField(searchable=True)

        class Meta:
            name = "sources_brochures"

        @classmethod
        def translated_class(cls):
            return Brochure

    try:
        assert "language" in Brochures.get_fields()
        backend = backends["default"]
        backend.setup(Brochures)
        rows = [Brochure(1, "Kettles", "en"), Brochure(2, "Ketels", "nl")]
        backend.upsert(Brochures, Brochures.prepare_many(rows)).wait()
        dutch = Brochures.search().language("nl").execute()
        assert [hit.id for hit in dutch.hits] == ["2"], "only Dutch objects"
        assert [hit.id for hit in Brochures.search().execute().hits] == ["1"]
    finally:
        translations.register(None)
