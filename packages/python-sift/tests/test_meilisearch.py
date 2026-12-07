"""Meilisearch runs the shared suite plus its own mapping tests."""

from collections.abc import Iterator

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.exceptions import DocumentError, UnsupportedFeature
from python_sift.query import cursor
from python_sift.testing import (
    PLACES,
    BackendConformance,
    ConformancePlaceIndex,
)

pytestmark = pytest.mark.containers


class TestMeilisearchBackend(BackendConformance):
    @pytest.fixture
    def alias(self, search_backends, meilisearch_url) -> Iterator[str]:
        search_backends["engine"] = {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {"url": meilisearch_url, "index_prefix": "sift_test_"},
        }
        backends.close_all()
        yield "engine"

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter": 'kind = "cabin"'}

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]

    def test_native_hooks_narrow_facet_value_searches_too(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter": 'kind = "cabin"'}

        kind = ConformancePlaceIndex.kind
        hooked = search.native(only_cabins)
        assert [(b.value, b.count) for b in hooked.facet_values(kind, "c")] == [
            ("cabin", 1)
        ]
        assert hooked.facet_values(kind, "ap") == []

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

    def test_pinned_documents_lead_sorted_hits(self, search) -> None:
        index = ConformancePlaceIndex
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        ordered = pinned.order_by(index.price.asc()).execute()
        assert [hit.id for hit in ordered] == ["2", "3", "1", "4"]

    def test_combinations_meilisearch_cant_run_are_refused(self, search) -> None:
        index = ConformancePlaceIndex
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        ordered = pinned.order_by(index.price.asc()).page(1, size=2)
        assert ordered.execute().next_cursor is None, "no cursor that can't be used"
        fingerprint = cursor.sort_fingerprint(ordered.spec.sort, True)
        with pytest.raises(UnsupportedFeature, match="pinned"):
            ordered.after(cursor.encode([90, "3"], fingerprint)).execute()
        nearest = search.query(index.embedding.nearest((0, 1, 0), k=2))
        with pytest.raises(UnsupportedFeature, match="nearest"):
            nearest.order_by(index.price.asc()).execute()

    def test_list_fields_tokenize_in_their_language(self, backend) -> None:
        from python_sift.backends.meilisearch.schema import settings_for

        class NotesIndex(sift.Index):
            tags = sift.ListField(sift.TextField(language="nl"))

            class Meta:
                name = "notes"

        localized = settings_for(NotesIndex, [])["localizedAttributes"]
        assert localized == [{"attributePatterns": ["tags"], "locales": ["nld"]}]

    def test_ids_too_long_for_a_key_are_refused(self, backend) -> None:
        index = ConformancePlaceIndex
        place = index.prepare({**PLACES[0], "id": "/" * 200})  # 600 characters
        with pytest.raises(DocumentError, match="document id"):
            backend.upsert(index, [place])

    @pytest.mark.usefixtures("changes_places")
    def test_ids_differing_in_case_stay_apart(self, backend, search) -> None:
        index = ConformancePlaceIndex
        places = [index.prepare({**PLACES[0], "id": key}) for key in ("Ab", "ab")]
        backend.upsert(index, places).wait()
        assert [
            hit.id for hit in search.filter(sift.DocumentIds(("Ab",))).execute()
        ] == ["Ab"]
        backend.delete(index, ["ab"]).wait()
        assert "Ab" in [hit.id for hit in search.execute()]

    def test_settings(self, backend) -> None:
        assert isinstance(backend, MeilisearchBackend)
        settings = backend.client.index(
            backend.index_uid(ConformancePlaceIndex)
        ).get_settings()
        assert settings["searchableAttributes"] == ["title", "body"]
        assert settings["rankingRules"][0] == "sort"
        assert "sift_n_listed" in settings["sortableAttributes"]
        assert "_geo" in settings["filterableAttributes"]

    def test_native_synonyms(self, backend, search) -> None:
        from python_sift.query.synonyms import parse

        assert (
            backend.features.support(sift.Feature.TEXT_SYNONYMS) is sift.Support.NATIVE
        )
        backend.set_synonyms(ConformancePlaceIndex, parse(["hut, cabin"]))
        try:
            assert [hit.id for hit in search.query("hut").execute()] == ["3"]
            strict = sift.Match("forest hut", operator=sift.Operator.AND)
            assert [hit.id for hit in search.query(strict).execute()] == ["3"]
        finally:
            backend.set_synonyms(ConformancePlaceIndex, parse([]))

    def test_native_stopwords(self, backend, search) -> None:
        backend.set_stopwords(ConformancePlaceIndex, frozenset({"the", "in"}))
        try:
            found = [hit.id for hit in search.query("cabin in the").execute()]
            assert found == ["3"]
        finally:
            backend.set_stopwords(ConformancePlaceIndex, frozenset())
