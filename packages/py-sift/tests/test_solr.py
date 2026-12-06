"""Solr runs the shared suite plus its own tests."""

from collections.abc import Iterator

import pytest

import sift
from sift.backends.base.handler import backends
from sift.backends.solr import schema_for, solr_name
from sift.testing import (
    PRODUCTS,
    BackendConformance,
    ConformancePlaceIndex,
    ConformanceProductIndex,
)

pytestmark = pytest.mark.containers


class TestSolrBackend(BackendConformance):
    @pytest.fixture
    def alias(self, search_backends, solr_url) -> Iterator[str]:
        search_backends["engine"] = {
            "BACKEND": "sift.backends.solr.SolrBackend",
            "OPTIONS": {"url": solr_url, "index_prefix": "sift_test_"},
        }
        backends.close_all()
        yield "engine"

    def test_native_hook_receives_the_request_body(self, search) -> None:
        def only_cabins(body):
            return {**body, "filter": [*body["filter"], "kind:cabin"]}

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_cursors_walk_a_distance_sort(self, search) -> None:
        index = ConformancePlaceIndex
        utrecht = sift.GeoPoint(52.09, 5.12)
        walk = search.order_by(index.location.by_distance(utrecht)).page(1, size=1)
        seen, page = [], walk.execute()
        while True:
            seen += [hit.id for hit in page]
            if page.next_cursor is None:
                break
            page = walk.after(page.next_cursor).execute()
        assert seen == ["3", "1", "2", "4"]

    def test_deleting_a_document_removes_its_elements(self, backend) -> None:
        index = ConformanceProductIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(PRODUCTS)).wait()
        backend.delete(index, ["1"]).wait()
        red = index.variants.match(index.variants.color == "red")
        found = index.search().using(backend.alias).filter(red).execute()
        assert [hit.id for hit in found] == ["2"]
        everything = backend.client.post(
            f"/{backend.alias_name(index)}/query", json={"query": "*:*", "limit": 0}
        ).json()
        assert everything["response"]["numFound"] == 5, "2 and 3, plus 2's elements"
        backend.clear(index).wait()


def test_schema_fields_follow_the_index():
    _types, fields = schema_for(ConformancePlaceIndex)
    by_name = {spec["name"]: spec for spec in fields}
    assert by_name["kind"]["type"] == "string"
    assert by_name["amenities"]["multiValued"] is True
    assert by_name["price"]["type"] == "plong"
    assert solr_name("author.name") == "author__name"
