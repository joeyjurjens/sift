"""Meilisearch runs the shared suite plus its own mapping tests."""

from collections.abc import Iterator

import pytest

import django_sift as sift
from django_sift.backends.meilisearch import MeilisearchBackend
from django_sift.core.backends.handler import backends
from django_sift.core.exceptions import UnsupportedFeature
from django_sift.core.testing import (
    PLACES,
    BackendConformance,
    ConformancePlaceIndex,
)

pytestmark = pytest.mark.containers


class TestMeilisearchBackend(BackendConformance):
    @pytest.fixture
    def alias(self, settings, meilisearch_url) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "engine": {
                "BACKEND": "django_sift.backends.meilisearch.MeilisearchBackend",
                "OPTIONS": {"url": meilisearch_url, "index_prefix": "sift_test_"},
            },
        }
        backends.close_all()
        yield "engine"

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter": 'kind = "cabin"'}

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]

    def test_text_combinations_are_refused(self, search) -> None:
        with pytest.raises(UnsupportedFeature):
            search.query(sift.Match("sea") | sift.Match("cabin")).execute()

    def test_sort_then_relevance(self, search) -> None:
        index = ConformancePlaceIndex
        ordered = search.query("sea").order_by(index.price.asc())
        assert [hit.id for hit in ordered.execute()] == ["1", "4", "2"]
        with pytest.raises(UnsupportedFeature):
            search.query("sea").order_by(sift.score.desc(), index.price.asc()).execute()

    def test_pinned_pages(self, search) -> None:
        pinned = search.query(sift.Pinned(("3", "2"), sift.Match("sea")))
        first = [hit.id for hit in pinned.page(1, size=3).execute()]
        second = pinned.page(2, size=3).execute()
        assert first[:2] == ["3", "2"]
        assert len(first) + len(second.hits) == 4 and second.total == 4

    def test_invalid_ids_are_refused(self, backend) -> None:
        index = ConformancePlaceIndex
        with pytest.raises(ValueError, match="Meilisearch ids"):
            backend.upsert(index, [index.prepare({**PLACES[0], "id": "a/b"})])

    def test_settings(self, backend) -> None:
        assert isinstance(backend, MeilisearchBackend)
        settings = backend.client.index(
            backend.index_uid(ConformancePlaceIndex)
        ).get_settings()
        assert settings["searchableAttributes"] == ["title", "body"]
        assert settings["rankingRules"][0] == "sort"
        assert "sift_n_listed" in settings["sortableAttributes"]
        assert "_geo" in settings["filterableAttributes"]
