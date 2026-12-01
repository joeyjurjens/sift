import datetime as dt
from collections.abc import Iterator

import pytest
from elasticsearch.dsl import Q, Search

from django_sift.core.backends.elasticsearch import ElasticsearchBackend, mapping_for
from django_sift.core.backends.handler import backends
from django_sift.core.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class TestElasticsearchBackend(BackendConformance):
    @pytest.fixture
    def alias(self, settings, elasticsearch_url: str) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "elasticsearch": {
                "BACKEND": "django_sift.core.backends.elasticsearch.ElasticsearchBackend",
                "OPTIONS": {"hosts": [elasticsearch_url], "index_prefix": "sift-test-"},
            },
        }
        backends.close_all()
        yield "elasticsearch"

    def test_native_hook_receives_the_dsl_search(self, search) -> None:
        def only_cabins(request: Search) -> Search:
            return request.filter(Q("term", kind="cabin"))

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert "hits" in results.raw

    def test_rebuild_moves_the_alias_and_drops_the_old_index(self, backend) -> None:
        assert isinstance(backend, ElasticsearchBackend)
        index = ConformancePlaceIndex
        alias = backend.alias_name(index)
        before = set(backend.client.indices.get_alias(name=alias))
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare({"id": 1, **_minimal()})])
        rebuild.promote()
        after = set(backend.client.indices.get_alias(name=alias))
        assert len(after) == 1
        assert after.isdisjoint(before)
        assert not backend.client.indices.exists(index=list(before))


def _minimal() -> dict[str, object]:
    return {
        "title": "t",
        "body": "b",
        "kind": "k",
        "amenities": [],
        "price": 1,
        "listed": dt.date(2026, 1, 1),
        "location": None,
    }


def test_mapping_follows_field_declarations() -> None:
    properties = mapping_for(ConformancePlaceIndex)["properties"]
    assert properties["title"] == {"type": "text"}
    assert properties["kind"] == {"type": "keyword"}
    assert properties["amenities"] == {"type": "keyword"}
    assert properties["price"] == {"type": "long"}
    assert properties["location"] == {"type": "geo_point"}
