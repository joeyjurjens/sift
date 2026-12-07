"""Typesense runs the shared suite plus its own mapping tests."""

from collections.abc import Iterator

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.backends.typesense import TypesenseBackend
from python_sift.exceptions import SiftError, UnsupportedFeature
from python_sift.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class TestTypesenseBackend(BackendConformance):
    @pytest.fixture
    def alias(self, search_backends, typesense_url) -> Iterator[str]:
        search_backends["engine"] = {
            "BACKEND": "python_sift.backends.typesense.TypesenseBackend",
            "OPTIONS": {
                "nodes": [typesense_url],
                "api_key": "sift-test",
                "index_prefix": "sift_test_",
            },
        }
        backends.close_all()
        yield "engine"

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter_by": "kind:=cabin"}

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_native_hooks_narrow_facet_value_searches_too(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter_by": "kind:=cabin"}

        kind = ConformancePlaceIndex.kind
        hooked = search.native(only_cabins)
        assert [(b.value, b.count) for b in hooked.facet_values(kind, "c")] == [
            ("cabin", 1)
        ]
        assert hooked.facet_values(kind, "ap") == []

    def test_negations_are_pushed_down(self, search) -> None:
        index = ConformancePlaceIndex
        hits = search.exclude((index.price > 100) & (index.kind == "apartment"))
        assert sorted(hit.id for hit in hits.execute()) == ["1", "3"]
        outside = search.exclude(index.price.range(100, 160))
        assert sorted(hit.id for hit in outside.execute()) == ["2", "3"]
        with pytest.raises(UnsupportedFeature):
            search.exclude(index.kind.startswith("c")).execute()

    def test_prefixes_cant_rewrite_the_filter(self, search) -> None:
        index = ConformancePlaceIndex
        sneaky = search.filter(index.kind.startswith("x) || (price:>0"))
        try:
            assert sneaky.execute().total == 0
        except SiftError:
            pass  # refused is fine too, as long as it's sift's error
        assert [
            hit.id for hit in search.filter(index.kind.startswith("cab")).execute()
        ] == ["3"]

    def test_pinned_ids_typesense_cant_express_are_refused(self, search) -> None:
        for doc_id in ("a,b", " a", ""):  # colons are fine: the last one counts
            pinned = search.query(sift.Pinned((doc_id,), sift.Match("sea")))
            with pytest.raises(UnsupportedFeature):
                pinned.execute()

    def test_fractional_range_bounds_on_whole_numbers(self, search) -> None:
        index = ConformancePlaceIndex
        prices = index.price.ranges([(89.5, 120.5), (120.5, None)])
        results = search.facet(prices).execute()
        counts = [b.count for b in results.facets[index.price].buckets]
        assert counts == [2, 2]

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
