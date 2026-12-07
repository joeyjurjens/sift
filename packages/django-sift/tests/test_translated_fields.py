"""Translated fields in Django: the project's i18n package (modeltranslation,
parler, or the plain columns) decides what's translated, searches follow
the request's language, and generated forms name a translated field once."""

from typing import Any

from django.utils import translation

import pytest

import django_sift as sift
from django_sift.forms import FacetField
from django_sift.forms.managed import default_form
from django_sift.translations import ModelTranslation, Parler
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.schema import translations
from tests.i18napp.models import Book, Recipe

pytestmark = pytest.mark.django_db


class ShopIndex(sift.Index):
    title = sift.TextField(searchable=True, translate=True)
    category = sift.KeywordField(filterable=True, facetable=True, translate=True)

    class Meta:
        name = "translated_shop"


class BookIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)  # translated: modeltranslation says so
    isbn = sift.KeywordField(filterable=True)

    class Meta:
        model = Book
        name = "translated_books"


class RecipeIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True)  # translated: parler says so
    code = sift.KeywordField(filterable=True)

    class Meta:
        model = Recipe
        name = "translated_recipes"


ROWS = [
    {
        "id": "1",
        "title_en": "Copper kettle",
        "title_nl": "Koperen ketel",
        "category_en": "Kitchen",
        "category_nl": "Keuken",
    },
]


@pytest.fixture(autouse=True)
def documents():
    backend = backends["default"]
    backend.setup(ShopIndex)
    backend.upsert(ShopIndex, ShopIndex.prepare_many(ROWS)).wait()
    yield
    backend.clear(ShopIndex).wait()


def test_the_installed_packages_are_the_source():
    found = translations.source()
    assert isinstance(found, translations.Combined)
    assert [type(s) for s in found.sources][:2] == [ModelTranslation, Parler]
    assert tuple(found.languages()) == ("en", "nl")


def test_searches_follow_the_active_django_language():
    with translation.override("nl"):
        found = ShopIndex.search().query("koperen").execute()
        assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    with translation.override("en"):
        assert ShopIndex.search().query("koperen").execute().total == 0


def test_modeltranslation_fields_are_translated_by_themselves():
    assert {"title_en", "title_nl", "isbn"} <= set(BookIndex.get_fields())
    book = Book.objects.create(isbn="1", title_en="Kettles", title_nl="Ketels")
    indexing.update(BookIndex, [book])
    with translation.override("nl"):
        found = BookIndex.search().query("ketels").execute()
    assert [hit.doc.title for hit in found] == ["Ketels"]
    indexing.clear(BookIndex)


def test_parler_fields_are_translated_by_themselves():
    assert {"name_en", "name_nl", "code"} <= set(RecipeIndex.get_fields())
    recipe = Recipe.objects.create(code="R1")
    recipe.set_current_language("en")
    recipe.name = "Pancakes"
    recipe.set_current_language("nl")
    recipe.name = "Pannenkoeken"
    recipe.save()
    doc = RecipeIndex.prepare(recipe)
    assert (doc.data["name_en"], doc.data["name_nl"]) == ("Pancakes", "Pannenkoeken")


def test_the_default_form_has_one_facet_per_translated_field():
    form_class = default_form(ShopIndex)
    assert "category" in form_class.base_fields
    assert "category_nl" not in form_class.base_fields
    form = form_class(data={"category": ["Keuken"]})
    with translation.override("nl"):
        results = form.apply_to(ShopIndex.search()).execute()
        form.update_from(results)
    assert results.total == 1
    field = form.fields["category"]
    assert isinstance(field, FacetField)
    choices: Any = field.choices
    assert [label for _, label in choices] == ["Keuken (1)"]


@pytest.fixture
def registered():
    from python_sift.registry import registry

    registry.register(ShopIndex)
    yield
    registry.unregister(ShopIndex)


def test_the_console_lists_a_translated_field_once(registered, admin_client):
    fields = "/admin/django_sift/searchindex/translated_shop/fields/"
    page = admin_client.get(fields).content.decode()
    assert page.count('class="sift-row-link"') == 2, "title and category"
    assert "per language:" in page
    assert f'href="{fields}title_nl/"' in page
    member = admin_client.get(fields + "title_nl/").content.decode()
    assert "the settings for “nl”" in member
    assert f'href="{fields}title_en/"' in member and 'aria-current="page">nl' in member
