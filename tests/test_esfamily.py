"""Elasticsearch and OpenSearch run the shared suite plus these family tests."""

import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest

import django_sift as sift
from django_sift.backends.esfamily import query as es
from django_sift.backends.esfamily.base import ESFamilyBackend, mapping_for
from django_sift.core.backends.handler import backends
from django_sift.core.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class ESFamilyConformance(BackendConformance):
    backend_path: str
    url_fixture: str

    @pytest.fixture
    def alias(self, settings, request) -> Iterator[str]:
        url = request.getfixturevalue(self.url_fixture)
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "engine": {
                "BACKEND": self.backend_path,
                "OPTIONS": {"hosts": [url], "index_prefix": "sift-test-"},
            },
        }
        backends.close_all()
        yield "engine"

    def only_cabins(self, request: Any) -> Any:
        raise NotImplementedError

    def test_native_hook_receives_the_dsl_search(self, search) -> None:
        results = search.native(self.only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert "hits" in results.raw

    def test_rebuild_moves_the_alias_and_drops_the_old_index(self, backend) -> None:
        assert isinstance(backend, ESFamilyBackend)
        index = ConformancePlaceIndex
        alias = backend.alias_name(index)
        before = set(backend.alias_indices(alias))
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(MINIMAL)])
        rebuild.promote()
        after = set(backend.alias_indices(alias))
        assert len(after) == 1
        assert after.isdisjoint(before)
        assert all(not backend.alias_indices(name) for name in before)

    def test_first_rebuild_creates_the_alias(self, backend) -> None:
        assert isinstance(backend, ESFamilyBackend)
        index = ConformancePlaceIndex
        for name in backend.alias_indices(backend.alias_name(index)):
            backend.delete_index(name)
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(MINIMAL)])
        rebuild.promote()
        assert len(backend.alias_indices(backend.alias_name(index))) == 1

    def test_function_score_reorders_by_a_field(self, search) -> None:
        index = ConformancePlaceIndex
        by_price = es.FunctionScore(
            sift.Match("sea"),
            functions=(es.field_value_factor(index.price),),
            boost_mode="replace",
        )
        assert [hit.id for hit in search.query(by_price).execute()] == ["2", "4", "1"]

    def test_decay_prefers_values_near_the_origin(self, search) -> None:
        index = ConformancePlaceIndex
        near_march = es.FunctionScore(
            None,
            functions=(
                es.decay(index.listed, origin=dt.date(2026, 3, 1), scale="10d"),
            ),
            boost_mode="replace",
        )
        assert [hit.id for hit in search.query(near_march).execute()][0] == "4"

    def test_raw_query_works_in_search_and_filter(self, search) -> None:
        raw = es.RawQuery({"match_phrase_prefix": {"title": "sea v"}})
        assert [hit.id for hit in search.query(raw).execute()] == ["4"]
        assert [hit.id for hit in search.filter(raw).execute()] == ["4"]

    def test_engine_nodes_combine_with_common_filters(self, search) -> None:
        index = ConformancePlaceIndex
        results = search.query(
            es.FunctionScore(
                sift.Match("sea"), functions=(es.field_value_factor(index.price),)
            )
        ).filter(index.kind == "apartment")
        assert sorted(hit.id for hit in results.execute()) == ["2", "4"]


class TestElasticsearchBackend(ESFamilyConformance):
    backend_path = "django_sift.backends.elasticsearch.ElasticsearchBackend"
    url_fixture = "elasticsearch_url"

    def test_pinned_ids_come_first(self, search) -> None:
        pinned = es.Pinned(("3",), sift.Match("sea"))
        assert [hit.id for hit in search.query(pinned).execute()] == [
            "3",
            "4",
            "1",
            "2",
        ]

    def only_cabins(self, request: Any) -> Any:
        from elasticsearch.dsl import Q

        return request.filter(Q("term", kind="cabin"))


class TestOpenSearchBackend(ESFamilyConformance):
    backend_path = "django_sift.backends.opensearch.OpenSearchBackend"
    url_fixture = "opensearch_url"

    def test_pinned_is_elasticsearch_only(self, search) -> None:
        with pytest.raises(
            sift.UnsupportedFeature, match="only works on elasticsearch"
        ):
            search.query(es.Pinned(("3",), sift.Match("sea"))).execute()

    def only_cabins(self, request: Any) -> Any:
        from opensearchpy.helpers.query import Q

        return request.filter(Q("term", kind="cabin"))


MINIMAL: dict[str, object] = {
    "id": 1,
    "title": "t",
    "body": "b",
    "kind": "k",
    "amenities": [],
    "price": 1,
    "listed": dt.date(2026, 1, 1),
    "location": None,
}


@pytest.mark.parametrize("family", ["elasticsearch", "opensearch"])
def test_mapping_follows_field_declarations(family: str) -> None:
    properties = mapping_for(ConformancePlaceIndex, family)["properties"]
    assert properties["title"] == {"type": "search_as_you_type"}  # autocomplete=True
    assert properties["body"] == {"type": "text"}
    assert properties["kind"] == {"type": "keyword"}
    assert properties["amenities"] == {"type": "keyword"}
    assert properties["price"] == {"type": "long"}
    assert properties["location"] == {"type": "geo_point"}
    assert properties["sift_id"] == {"type": "keyword"}  # the cursor tiebreak
