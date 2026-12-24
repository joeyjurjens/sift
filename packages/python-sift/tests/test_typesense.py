"""Typesense runs the shared suite plus its own mapping tests."""

import datetime as dt

import pytest

import python_sift as sift
from python_sift.backends.typesense import TypesenseBackend
from python_sift.exceptions import BackendError, SiftError, UnsupportedFeature
from python_sift.query.nodes import And
from python_sift.testing import BackendConformance, ConformancePlaceIndex
from python_sift.testing.base import ids
from python_sift.testing.ranking import GOODS, Goods

pytestmark = pytest.mark.containers

DAY = dt.timedelta(days=1)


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
    def test_groups_are_counted_whatever_the_engine_estimates(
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
        found = ranked.execute()
        assert found.total == 3 and found.total_is_exact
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

    def test_boosts_never_lift_a_weaker_match_over_a_better_one(
        self, backend, loaded
    ) -> None:
        class Lamps(sift.Index):
            title = sift.TextField(boost=5)
            note = sift.TextField()
            stock = sift.IntegerField(filterable=True, sortable=True, null=True)

            class Meta:
                name = "sift_boosted_lamps"

        rows = [
            {"id": f"best{n}", "title": "red lamp", "note": "", "stock": n or None}
            for n in range(12)
        ]
        rows += [
            {"id": f"weak{n}", "title": "table", "note": "red lamp", "stock": 90 + n}
            for n in range(12)
        ]
        search = loaded.ensure(backend, Lamps, rows).page(1, size=30)
        typed = search.query("red lamp")
        plenty = Lamps.stock > 5
        for ranked in (
            typed.boost_if(plenty, factor=1000),
            typed.boost_if(~plenty, factor=0.001),
            typed.boost(Lamps.stock, weight=1000),
        ):
            found = ids(ranked)
            assert [key[:4] for key in found] == ["best"] * 12 + ["weak"] * 12
            assert set(found[:6]) == {f"best{n}" for n in range(6, 12)}
        by_stock = ids(typed.boost(Lamps.stock))
        assert by_stock[:12] == [f"best{n}" for n in range(11, -1, -1)]
        # A condition goes before a value, whatever their sizes are.
        few = typed.boost(Lamps.stock, weight=1000).boost_if(~plenty, factor=1.1)
        assert ids(few)[:2] == ["best5", "best4"]

    def test_documents_without_a_value_are_outside_a_condition(self, backend, loaded):
        search = loaded.ensure(backend, Goods, GOODS).page(1, size=len(GOODS))
        unsized = {str(row["id"]) for row in GOODS if row["size"] is None}
        assert set(ids(search.boost_if(Goods.size >= 0, factor=0.5))[:11]) == unsized
        assert set(ids(search.boost_if(~(Goods.size >= 0), factor=2))[:11]) == unsized

    def test_boosts_typesense_cant_rank_by_are_refused(self, backend, search) -> None:
        index = ConformancePlaceIndex
        started = search.boost_if(index.kind.startswith("c"), factor=2)
        with pytest.raises(UnsupportedFeature, match="startswith"):
            started.execute()
        assert not backend.can_boost(index, started.spec)
        twice = search.boost(index.price).boost_distance(
            index.location, sift.GeoPoint(52, 5), half_life_km=5
        )
        with pytest.raises(UnsupportedFeature, match="2 values in one search"):
            twice.execute()
        ordered = search.query("sea").order_by(sift.score.desc(), index.price.asc())
        condition = index.kind == "cottage"
        assert ordered.boost_if(condition, factor=2).execute().total == 3
        full = ordered.boost_if(condition, factor=2).boost(index.listed, half_life=DAY)
        with pytest.raises(UnsupportedFeature, match="4 sort keys"):
            full.execute()

    def test_long_conditions_run_or_are_refused_before_they_are_sent(
        self, backend, loaded
    ) -> None:
        search = loaded.ensure(backend, Goods, GOODS).page(1, size=len(GOODS))
        price, shelf = Goods.price, Goods.shelf

        def values(count, start=100):
            return [f"value {n}" for n in range(start, start + count)]

        def apart(count):
            nodes = [price != 1000 + n for n in range(count)]
            return And(tuple(nodes))

        many = ~shelf.any_of([*values(400), "top"])
        assert search.filter(many).execute().total == 21
        cases = {
            "is not, two rules": [many, ~shelf.any_of(values(26))],
            "is not, five rules": [~shelf.any_of(values(11, n)) for n in range(5)],
            "is not, whole numbers": [~price.any_of(range(1, 300))],
            "as long as it goes": [apart(25), ~(price == 3) & apart(24)],
            "one more": [apart(26), apart(25)],
            "one alone": [apart(51)],
        }
        for name, conditions in cases.items():
            ranked = search
            for condition in conditions:
                ranked = ranked.boost_if(condition, factor=3)
            taken = backend.can_boost(Goods, ranked.rewritten())
            assert taken is (name not in ("one more", "one alone")), name
            for one in (ranked, ranked.query("lamp")):
                if taken:
                    assert one.execute().total == len(GOODS), name
                else:
                    with pytest.raises(UnsupportedFeature, match="comparisons"):
                        one.execute()

    def test_rules_the_engine_refuses_are_left_out(
        self, backend, search, monkeypatch
    ) -> None:
        """An expression sift misjudged fails in the engine itself."""
        from python_sift.backends.typesense import planning

        monkeypatch.setattr(planning, "MAX_OPERATIONS", 10**6)
        index = ConformancePlaceIndex
        broken = And(tuple(index.price != 1000 + n for n in range(90)))
        own = search.query("sea").boost_if(broken, factor=2)
        with pytest.raises(BackendError, match="eval"):
            own.execute()
        (boost,) = own.spec.boosts
        lifted = search.query("sea").boost_if(index.kind == "cottage", factor=1.5)
        found = backend.execute(index, lifted.spec.lifted(boost))
        assert [hit.id for hit in found] == ids(lifted)
        assert found.spec.boosts == lifted.spec.boosts

    def test_numbers_typesense_cant_hold_are_still_answered(self, backend, loaded):
        class Weights(sift.Index):
            grams = sift.FloatField(filterable=True, null=True)
            count = sift.IntegerField(filterable=True, facetable=True)

            class Meta:
                name = "sift_typesense_weights"

        rows = [{"id": n, "grams": n / 2 or None, "count": n} for n in range(4)]
        search = loaded.ensure(backend, Weights, rows)
        for condition, expected in (
            (Weights.grams < 1e300, 3),
            (Weights.grams > 1e300, 0),
            (Weights.grams > -1e300, 3),
            (Weights.grams > 1e-300, 3),
            (Weights.grams.range(1e-300, 1e300), 3),
            (~(Weights.grams < 1e300), 1),
            # Typesense never answers these as they are.
            (Weights.count < 10**30, 4),
            (Weights.count > -(10**30), 4),
            (Weights.count == 10**30, 0),
            (Weights.count.any_of([1, 2**63]), 1),
            (Weights.count.range(1, 10**20), 3),
        ):
            assert search.filter(condition).execute().total == expected, condition
            assert search.boost_if(condition, factor=2).execute().total == 4
        ranges = Weights.count.ranges([(None, 2), (2, 10**30)])
        found = search.facet(ranges).execute().facets[Weights.count]
        assert [bucket.count for bucket in found.buckets] == [2, 2]

    def test_whole_codes_follow_boosts_and_then_the_next_field(self, backend, loaded):
        class Spares(sift.Index):
            title = sift.TextField()
            code = sift.KeywordField(searchable=True, filterable=True)
            price = sift.IntegerField(filterable=True, sortable=True)

            class Meta:
                name = "sift_typesense_spares"

        rows = [
            {"id": n, "title": "Spare", "code": "K7", "price": 10 - n} for n in range(4)
        ]
        ranked = loaded.ensure(backend, Spares, rows).query("K7")
        ordered = ranked.order_by(sift.score.desc(), Spares.price.asc())
        assert ids(ordered) == ["3", "2", "1", "0"]
        lifted = ordered.boost_if(Spares.price == 9, factor=2)
        assert ids(lifted) == ["1", "3", "2", "0"]
        assert ids(lifted.page(2, size=2)) == ["2", "0"]

    def test_documents_without_a_value_are_groups_of_their_own(self, backend, loaded):
        class Loose(sift.Index):
            title = sift.TextField()
            family = sift.KeywordField(facetable=True, null=True)
            look = sift.VectorField(dims=2)

            class Meta:
                name = "sift_typesense_loose"

        rows = [
            {
                "id": n,
                "title": "lamp",
                "family": None if n < 5 else f"family {n % 80}",
                "look": (1.0, n / 200),
            }
            for n in range(200)
        ]
        search = loaded.ensure(backend, Loose, rows).page(1, size=250)
        for ranked in (search, search.query("lamp")):
            grouped = ranked.collapse(Loose.family).execute()
            assert len(grouped) == grouped.total == 85 and grouped.total_is_exact
        # The groups already ranked are left out below them, all at once.
        near = Loose.look.nearest((1, 0), k=20)
        mixed = search.query("lamp").hybrid("lamp", near).collapse(Loose.family)
        assert len(mixed.execute()) == 85
        pins = tuple(str(n) for n in range(5, 75))
        pinned = search.query(sift.Pinned(pins, sift.Match("lamp")))
        found = ids(pinned.collapse(Loose.family))
        assert found[:70] == list(pins) and len(found) == 85

    def test_the_vector_search_weighs_enough_candidates(self, backend) -> None:
        index = ConformancePlaceIndex
        near = index.search().query(index.embedding.nearest((1, 0, 0), k=2))
        asked = backend.request(index, near.spec)["searches"][0]["vector_query"]
        assert asked == "embedding:([1.0,0.0,0.0], k:2, ef:100)"
        own = TypesenseBackend("ts", {"OPTIONS": {"vector_ef": 300}})
        asked = own.request(index, near.spec)["searches"][0]["vector_query"]
        assert asked.endswith("ef:300)")

    def test_typed_punctuation_boosts_nothing(self, search) -> None:
        kind = ConformancePlaceIndex.kind
        assert search.boost_exact(kind).query("`").execute().total == 0

    def test_conditions_keep_filter_syntax_in_values(self, tricky) -> None:
        from python_sift.testing import TRICKY, ConformanceTrickyIndex

        label = ConformanceTrickyIndex.label
        for doc_id, value in TRICKY.items():
            ranked = tricky.boost_if(label == value, factor=2)
            assert ids(ranked)[0] in ids(tricky.filter(label == value)), doc_id

    def test_the_nearest_are_ordered_by_boosts_and_then_distance(self, search):
        index = ConformancePlaceIndex
        nearest = search.query(index.embedding.nearest((1, 0, 0), k=3))
        assert ids(nearest) == ["1", "4", "2"]
        assert ids(nearest.boost_if(index.price == 200, factor=1.5)) == ["2", "1", "4"]
        assert ids(nearest.boost(index.price)) == ["2", "4", "1"]
        ordered = nearest.boost_if(index.price == 200, factor=0.5)
        assert ids(ordered.order_by(sift.score.desc())) == ["1", "4", "2"]

    def test_setup_adds_new_fields_in_place(self, backend) -> None:
        assert isinstance(backend, TypesenseBackend)
        alias = backend.alias_name(ConformancePlaceIndex)
        before = backend.alias_target(alias)
        backend.setup(ConformancePlaceIndex)
        assert backend.alias_target(alias) == before
