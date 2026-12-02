"""Solr runs the shared suite plus its own tests."""

from collections.abc import Iterator

import pytest

from sift.backends.handler import backends
from sift.backends.solr import schema_for, solr_name
from sift.testing import BackendConformance, ConformancePlaceIndex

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


def test_schema_fields_follow_the_index():
    _types, fields = schema_for(ConformancePlaceIndex)
    by_name = {spec["name"]: spec for spec in fields}
    assert by_name["kind"]["type"] == "string"
    assert by_name["amenities"]["multiValued"] is True
    assert by_name["price"]["type"] == "plong"
    assert solr_name("author.name") == "author__name"
