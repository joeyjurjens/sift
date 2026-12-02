"""Typesense runs the shared suite plus its own mapping tests."""

from collections.abc import Iterator

import pytest

import django_sift as sift
from django_sift.backends.typesense import TypesenseBackend
from django_sift.core.backends.handler import backends
from django_sift.core.exceptions import UnsupportedFeature
from django_sift.core.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class TestTypesenseBackend(BackendConformance):
    @pytest.fixture
    def alias(self, settings, typesense_url) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "engine": {
                "BACKEND": "django_sift.backends.typesense.TypesenseBackend",
                "OPTIONS": {
                    "nodes": [typesense_url],
                    "api_key": "sift-test",
                    "index_prefix": "sift_test_",
                },
            },
        }
        backends.close_all()
        yield "engine"

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter_by": "kind:=cabin"}

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_negations_are_pushed_down(self, search) -> None:
        index = ConformancePlaceIndex
        hits = search.exclude((index.price > 100) & (index.kind == "apartment"))
        assert sorted(hit.id for hit in hits.execute()) == ["1", "3"]
        outside = search.exclude(index.price.range(100, 160))
        assert sorted(hit.id for hit in outside.execute()) == ["2", "3"]
        with pytest.raises(UnsupportedFeature):
            search.exclude(index.kind.startswith("c")).execute()

    def test_text_combinations_are_refused(self, search) -> None:
        with pytest.raises(UnsupportedFeature):
            search.query(sift.Match("sea") | sift.Match("cabin")).execute()

    def test_relevance_can_come_anywhere_in_the_sort(self, search) -> None:
        index = ConformancePlaceIndex
        ordered = search.query("sea").order_by(sift.score.desc(), index.price.asc())
        assert [hit.id for hit in ordered.execute()][0] == "4"

    def test_setup_adds_new_fields_in_place(self, backend) -> None:
        assert isinstance(backend, TypesenseBackend)
        alias = backend.alias_name(ConformancePlaceIndex)
        before = backend.alias_target(alias)
        backend.setup(ConformancePlaceIndex)
        assert backend.alias_target(alias) == before
