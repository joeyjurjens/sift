"""Translated fields in Django: searches follow the request's language, and
generated forms and profiles name a translated field once."""

from typing import Any

from django.utils import translation

import pytest

import sift
from django_sift import managed_forms
from django_sift.forms import FacetField
from sift.backends.handler import backends

pytestmark = pytest.mark.django_db


class ShopIndex(sift.Index):
    title = sift.translated(sift.TextField(searchable=True), languages=("en", "nl"))
    category = sift.translated(
        sift.KeywordField(filterable=True, facetable=True), languages=("en", "nl")
    )

    class Meta:
        name = "translated_shop"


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


def test_searches_follow_the_active_django_language():
    with translation.override("nl"):
        found = ShopIndex.search().query("koperen").execute()
        assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    with translation.override("en"):
        assert ShopIndex.search().query("koperen").execute().total == 0


def test_the_default_form_has_one_facet_per_translated_field():
    form_class = managed_forms.default_form(ShopIndex)
    assert "category" in form_class.base_fields
    assert "category_nl" not in form_class.base_fields
    form = form_class(data={"category": ["Keuken"]})
    with translation.override("nl"):
        results = form.get_search(ShopIndex.search()).execute()
        form.update_from(results)
    assert results.total == 1
    field = form.fields["category"]
    assert isinstance(field, FacetField)
    choices: Any = field.choices
    assert [label for _, label in choices] == ["Keuken (1)"]
