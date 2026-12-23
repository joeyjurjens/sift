"""Meilisearch runs the shared suite plus its own mapping tests."""

import pytest

import python_sift as sift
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
    def alias(self, meilisearch_backend: str) -> str:
        return meilisearch_backend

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

    def test_relevance_can_only_follow_a_sort(self, search) -> None:
        index = ConformancePlaceIndex
        ordered = search.query("sea").order_by(index.price.asc())
        assert [hit.id for hit in ordered.execute()] == ["1", "4", "2"]
        with pytest.raises(UnsupportedFeature):
            search.query("sea").order_by(sift.score.desc(), index.price.asc()).execute()

    def test_minimum_match_reports_a_truncated_window(self, search, monkeypatch):
        from python_sift.query import fusion

        monkeypatch.setattr(fusion, "MAX_WINDOW", 2)
        results = search.query(sift.Match("sea forest", at_least=1)).execute()
        assert results.total == len(results.hits) == 2
        assert not results.total_is_exact

    def test_pinned_documents_lead_the_first_page_only(self, search) -> None:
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

    def test_setup_writes_the_index_settings(self, backend) -> None:
        assert isinstance(backend, MeilisearchBackend)
        settings = backend.client.index(
            backend.index_uid(ConformancePlaceIndex)
        ).get_settings()
        assert settings["searchableAttributes"] == ["title", "body"]
        rules = settings["rankingRules"]
        assert rules[0] == "sort"
        assert rules.index("exactness") < rules.index("wordPosition")
        assert "sift_n_listed" in settings["sortableAttributes"]
        assert "_geo" in settings["filterableAttributes"]
