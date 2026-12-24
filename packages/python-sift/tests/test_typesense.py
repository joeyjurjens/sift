"""Typesense runs the shared suite plus its own mapping tests."""

import pytest

import python_sift as sift
from python_sift.backends.typesense import TypesenseBackend
from python_sift.exceptions import SiftError, UnsupportedFeature
from python_sift.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class TestTypesenseBackend(BackendConformance):
    @pytest.fixture
    def alias(self, typesense_backend: str) -> str:
        return typesense_backend

    @pytest.mark.parametrize("pins", [("4",), ("4", "2")])
    def test_collapsed_pins_replace_the_other_group_leaders(self, search, pins):
        index = ConformancePlaceIndex
        ranked = (
            search.query(sift.Pinned(pins, sift.Everything()))
            .order_by(index.price.desc())
            .collapse(index.kind)
        )
        assert [hit.id for hit in ranked.execute()] == ["4", "1", "3"]
        assert [hit.id for hit in ranked.scan(size=1)] == ["4", "1", "3"]

    @pytest.mark.parametrize("estimate", [2, 5])
    def test_scans_walk_past_group_estimates(
        self, backend, search, monkeypatch, estimate
    ):
        multi = backend._multi

        def estimated(queries):
            responses = multi(queries)
            responses[0]["found"] = estimate
            return responses

        monkeypatch.setattr(backend, "_multi", estimated)
        index = ConformancePlaceIndex
        ranked = search.order_by(index.price.desc()).collapse(index.kind)
        assert not ranked.execute().total_is_exact
        assert [hit.id for hit in ranked.scan(size=2)] == ["2", "1", "3"]
        second = sift.MultiSearch((ranked,)).page(2, size=2).execute()
        assert [hit.id for hit in second] == ["3"]
        assert second.total == 3

    def test_expanding_selected_counts_preserves_the_raw_page(self, search):
        kind = ConformancePlaceIndex.kind
        found = search.facet(kind.terms(size=1, multi=True).select("cabin")).execute()
        assert [(b.value, b.count) for b in found.facets[kind].buckets] == [
            ("apartment", 2),
            ("cabin", 1),
        ]
        assert len(found.raw[1]["facet_counts"][0]["counts"]) == 1

    def test_prefixes_expand_beyond_four_candidates(self, backend, loaded):
        class Codes(sift.Index):
            code = sift.KeywordField(searchable=True, filterable=True)
            title = sift.TextField()

            class Meta:
                name = "sift_prefix_candidates"

        rows = [
            {"id": i, "code": f"prefix{i}", "title": f"prefix{i}"} for i in range(301)
        ]
        search = loaded.ensure(backend, Codes, rows)
        for field in (Codes.code, Codes.title):
            found = search.query(
                sift.Autocomplete("prefix", fields=(field.boosted(1),))
            ).execute()
            assert found.total_is_exact and found.total == len(rows)
        codes = search.query(
            sift.Autocomplete("prefix", fields=(Codes.code.boosted(1),))
        )
        assert {hit.id for hit in codes.scan(size=100)} == {str(i) for i in range(301)}

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter_by": "kind:=cabin"}

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_native_filters_apply_to_separate_counts_and_pins(self, search):
        index = ConformancePlaceIndex

        def restrict(query):
            query["filter_by"] = " && ".join(
                f"({part})" for part in (query.get("filter_by"), "price:<150") if part
            )

        limited = search.native(restrict)
        found = limited.facet(
            index.kind.terms(multi=True).select("cabin"),
            index.price.ranges([(None, 100), (100, None)], stats=True),
        ).execute()
        assert [h.id for h in found] == ["3"]
        assert {b.value for b in found.facets[index.kind].buckets} == {
            "cottage",
            "cabin",
        }
        assert found.facets[index.price].stats == sift.Stats(90, 90)
        assert [b.count for b in found.facets[index.price].buckets] == [1, 0]
        pinned = limited.query(sift.Pinned(("2", "3"), sift.Everything())).execute()
        assert [h.id for h in pinned] == ["3", "1"]
        assert pinned.total == 2

    def test_native_hooks_narrow_facet_value_searches_too(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter_by": "kind:=cabin"}

        kind = ConformancePlaceIndex.kind
        hooked = search.native(only_cabins)
        assert [(b.value, b.count) for b in hooked.facet_values(kind, "c")] == [
            ("cabin", 1)
        ]
        assert hooked.facet_values(kind, "ap") == []

    def test_matching_one_element_can_be_excluded(self, products) -> None:
        from python_sift.testing.documents import ConformanceProductIndex

        variants = ConformanceProductIndex.variants
        red_small = variants.match((variants.color == "RED") & (variants.size == "s"))
        kept = {hit.id for hit in products.filter(red_small).execute()}
        left = {hit.id for hit in products.exclude(red_small).execute()}
        assert kept and left and kept | left == {"1", "2", "3"} and not kept & left
        with pytest.raises(UnsupportedFeature, match="excluding by match"):
            products.exclude(variants.match(variants.stock > 1)).execute()

    def test_equal_matches_are_ordered_by_a_field(self, search) -> None:
        index = ConformancePlaceIndex
        ranked = search.query("sea", fields=[index.body])
        for order, expected in ((index.price.desc(), "2"), (index.price.asc(), "1")):
            found = ranked.order_by(sift.score.desc(), order).execute()
            assert found.hits[0].id == expected

    def test_negations_are_pushed_down(self, search) -> None:
        index = ConformancePlaceIndex
        hits = search.exclude((index.price > 100) & (index.kind == "apartment"))
        assert sorted(hit.id for hit in hits.execute()) == ["1", "3"]
        outside = search.exclude(index.price.range(100, 160))
        assert sorted(hit.id for hit in outside.execute()) == ["2", "3"]
        others = search.exclude(index.kind.startswith("c"))
        assert sorted(hit.id for hit in others.execute()) == ["2", "4"]

    def test_list_negation_does_not_match_another_value(self, products):
        from python_sift.testing.documents import ConformanceProductIndex

        variants = ConformanceProductIndex.variants
        for condition in (
            variants.stock.range(1, 3),
            (variants.stock > 2) & (variants.color == "red"),
        ):
            with pytest.raises(UnsupportedFeature, match="comparison on a list"):
                products.exclude(condition).execute()

    def test_an_object_list_range_matches_one_value(self, backend, loaded):
        class Scores(sift.Object):
            values = sift.ListField(sift.IntegerField(), filterable=True)

        class Exam(sift.Index):
            scores = sift.ObjectField(Scores)

            class Meta:
                name = "sift_object_scores"

        exams = loaded.ensure(
            backend,
            Exam,
            [
                {"id": 1, "scores": {"values": [0, 4]}},
                {"id": 2, "scores": {"values": [0, 2]}},
            ],
        )
        found = exams.filter(**{"scores.values__range": (1, 3)}).execute()
        assert [hit.id for hit in found] == ["2"]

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
