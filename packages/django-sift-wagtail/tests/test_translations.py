"""The Wagtail adapter against real Wagtail: an object per locale
(``TranslatableMixin``), each indexed with its language, and searches
finding only the visitor's language's."""

from django.utils import translation

import pytest
from wagtail.models import Locale

import django_sift as sift
from django_sift_wagtail.translations import WagtailLocales
from python_sift import indexing
from python_sift.schema import translations
from python_sift.schema.translations import Combined
from tests.wagtailapp.models import Notice

pytestmark = pytest.mark.django_db


class NoticeIndex(sift.ModelIndex):
    title = sift.TextField(searchable=True)

    class Meta:
        model = Notice
        name = "wagtail_notices"


@pytest.fixture
def notices(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    english = Locale.objects.get_or_create(language_code="en")[0]
    dutch = Locale.objects.get_or_create(language_code="nl")[0]
    kettle = Notice.objects.create(title="Copper kettle", locale=english)
    # A snippet's translation comes back unsaved (a page's is saved).
    translated = kettle.copy_for_translation(dutch)
    translated.title = "Koperen ketel"
    translated.save()
    assert translated.translation_key == kettle.translation_key
    indexing.rebuild(NoticeIndex)
    yield
    indexing.clear(NoticeIndex)


def test_the_app_adds_wagtails_locales_to_the_project_source():
    # django_sift's ready() installed its source before this app's ran.
    source = translations.source()
    assert isinstance(source, Combined)
    assert any(isinstance(each, WagtailLocales) for each in source.sources)
    assert WagtailLocales().has_object_languages(Notice)
    assert not WagtailLocales().has_object_languages(Locale)


def test_each_object_is_stored_with_its_locale(notices):
    assert "language" in NoticeIndex.get_fields()
    stored = {
        hit.doc.title: hit.doc.language
        for hit in NoticeIndex.search().language("en").execute()
    }
    assert stored == {"Copper kettle": "en"}


def test_searches_find_their_languages_objects(notices):
    with translation.override("nl"):
        found = NoticeIndex.search().execute()
    assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    with translations.using("en"):
        assert NoticeIndex.search("kettle").execute().total == 1
        assert NoticeIndex.search("ketel").execute().total == 0
