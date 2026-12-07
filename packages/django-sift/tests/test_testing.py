"""The helpers projects test their searches with."""

from django.core.cache import cache
from django.test import TestCase, override_settings

import pytest

import django_sift as sift
from django_sift.configuration import rewrites
from django_sift.indexing import tracking
from django_sift.testing import SearchTestMixin, reset_search
from python_sift import indexing
from python_sift.testing import PLACES, ConformancePlaceIndex
from tests.testapp.sift import ArticleIndex

PlaceIndex = ConformancePlaceIndex


def test_override_settings_reaches_the_backends():
    before = sift.search_backends["default"]
    cached = {
        "default": {
            "BACKEND": "python_sift.backends.memory.MemoryBackend",
            "CACHE": {"ALIAS": "default"},
        }
    }
    with override_settings(SEARCH_BACKENDS=cached):
        inside = sift.search_backends["default"]
        assert inside is not before and inside.cache is not None
    after = sift.search_backends["default"]
    assert after is not inside and after.cache is None


@pytest.mark.django_db
def test_reset_search_forgets_documents_rules_batches_and_cached_results(settings):
    settings.SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.memory.MemoryBackend",
            "CACHE": {"ALIAS": "default"},
        }
    }
    indexing.update(PlaceIndex, PLACES)
    assert PlaceIndex.search().execute().total == 4
    ArticleIndex.search().execute()
    assert ArticleIndex.search().execute().from_cache
    rewrites.loader.get()
    cache.set(rewrites.VERSION_KEY, 1)
    settings.SEARCH_INDEXING = {"batch_window": 60}
    throttle = tracking._throttle()
    assert throttle is not None
    throttle.submit(("testapp.article", "default"), {})
    throttle.submit(("testapp.article", "default"), {"1": "1"})

    reset_search()

    assert rewrites.loader._loaded is None
    assert cache.get(rewrites.VERSION_KEY) is None
    assert PlaceIndex.search().cache(False).execute().total == 0
    assert not ArticleIndex.search().execute().from_cache
    assert not throttle._timers and not tracking._throttles


def test_the_fixture_resets_search_around_a_test(reset_search):
    assert PlaceIndex.search().execute().total == 0
    indexing.update(PlaceIndex, PLACES)


class TestSearchTestMixin(SearchTestMixin, TestCase):
    """Each test sees empty backends, whatever the one before it wrote."""

    def test_backends_start_empty(self):
        self.assertEqual(PlaceIndex.search().execute().total, 0)
        indexing.update(PlaceIndex, PLACES)

    def test_backends_start_empty_again(self):
        self.assertEqual(PlaceIndex.search().execute().total, 0)
        indexing.update(PlaceIndex, PLACES)
