"""Ranking: pinned documents, boosts and conditions."""

import datetime as dt
import math

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.nodes import Everything, Match, Pinned
from python_sift.query.search import Search
from python_sift.schema.fields import (
    DateTimeField,
    GeoPoint,
    IntegerField,
    KeywordField,
    TextField,
)
from python_sift.schema.index import Index
from python_sift.testing.base import (
    ConformanceBase,
    Loaded,
    aids,
    ids,
    requires,
    run_async,
)
from python_sift.testing.documents import (
    ConformancePlaceIndex,
    ConformanceProductIndex,
)
from python_sift.text.normalizers import Normalizer


class RankingConformance(ConformanceBase):
    def test_value_boosts_handle_missing_negative_future_and_old_values(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST)

        class Offers(Index):
            title = TextField()
            balance = IntegerField(filterable=True, null=True)
            published = DateTimeField(filterable=True, null=True)

            class Meta:
                name = "sift_value_offers"

        search = loaded.ensure(
            backend,
            Offers,
            [
                {"id": 1, "title": "missing", "balance": None, "published": None},
                {
                    "id": 2,
                    "title": "old",
                    "balance": -5,
                    "published": dt.datetime(2000, 1, 1, tzinfo=dt.UTC),
                },
                {
                    "id": 3,
                    "title": "future",
                    "balance": 0,
                    "published": dt.datetime.now(dt.UTC) + dt.timedelta(days=2),
                },
            ],
        )
        ranked = search.boost(Offers.balance).boost(
            Offers.published, half_life=dt.timedelta(seconds=1)
        )
        assert {hit.id: hit.score for hit in ranked.execute()} == pytest.approx(
            {"1": 1, "2": 1, "3": 2}
        )

    def test_proximity_boost_uses_the_tightest_span_before_paging(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.RANKING_BOOST)

        class Goods(Index):
            title = TextField()
            description = TextField()

            class Meta:
                name = "sift_proximity_goods"

        search = loaded.ensure(
            backend,
            Goods,
            [
                {"id": 1, "title": "desk lamp", "description": "lamp on a desk"},
                {"id": 2, "title": "desk lamp", "description": "desk reading lamp"},
                {"id": 3, "title": "desk lamp", "description": "desk, DESK lamp"},
            ],
        )
        plain = search.query("desk lamp", fields=[Goods.title])
        scores = {hit.id: hit.score or 0 for hit in plain.execute()}
        ranked = plain.boost_proximity(Goods.description, weight=2).only(Goods.title)
        found = ranked.execute()
        assert [hit.id for hit in found] == ["3", "2", "1"]
        assert [hit.score for hit in found] == pytest.approx(
            [scores["3"] * 3, scores["2"] * 2, scores["1"]]
        )
        assert all(hit.doc.description is None for hit in found)
        first = ranked.page(1, size=1).execute()
        assert first.total == 3 and first.next_cursor
        assert [hit.id for hit in ranked.scan(size=2)] == ["3", "2", "1"]
        next_page = ranked.page(1, size=2).after(first.next_cursor)
        assert run_async(backend, aids(next_page)) == ["2", "1"]

    def test_exact_boost_follows_the_query_and_normalizes_the_title(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.TEXT_MATCH)

        class Goods(Index):
            title = TextField(searchable=True)
            exact = KeywordField(
                variant_of="title", filterable=True, normalizer=Normalizer("lowercase")
            )

            class Meta:
                name = "sift_exact_titles"

        search = loaded.ensure(
            backend,
            Goods,
            [
                {"id": 1, "title": "Desk lamp"},
                {"id": 2, "title": "Lamp"},
                {"id": 3, "title": "Desk"},
            ],
        )
        ranked = (
            search.query("lamp").boost_exact(Goods.exact, factor=10).only(Goods.title)
        )
        assert ids(ranked) == ["2", "1"]
        assert ids(ranked.query("  lamp  ")) == ["2", "1"]
        assert run_async(backend, aids(ranked.query("desk"))) == ["3", "1"]
        assert ids(ranked.query(None)) == ids(search)
        demoted = search.boost_exact(Goods.exact, factor=0.01).query("lamp")
        assert ids(demoted) == ["1", "2"]
        assert ids(demoted.query("  lamp  ")) == ["1", "2"]

    def test_pinned_documents_lead_even_without_matching(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_PINNED, Feature.TEXT_MATCH)
        results = search.query(Pinned(("3", "2"), Match("sea"))).execute()
        found = [hit.id for hit in results]
        assert found[:2] == ["3", "2"], "pinned, in their order; 3 doesn't match 'sea'"
        assert sorted(found[2:]) == ["1", "4"]
        assert results.total == 4

    def test_facets_count_nonmatching_pins_once(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.RANKING_PINNED,
            Feature.TEXT_MATCH,
            Feature.FACET_RANGES,
            Feature.FACET_SEARCH,
        )
        index = ConformancePlaceIndex
        ranked = search.query(Pinned(("3", "2"), Match("sea")))
        found = (
            ranked.facet(
                index.kind.terms(),
                index.price.ranges([(None, 100), (100, None)], stats=True),
            )
            .page(2, size=1)
            .execute()
        )
        assert [hit.id for hit in found] == ["2"]
        counts = {b.value: b.count for b in found.facets[index.kind].buckets}
        assert counts == {"apartment": 2, "cottage": 1, "cabin": 1}
        prices = found.facets[index.price]
        assert [b.count for b in prices.buckets] == [1, 3]
        assert prices.stats and (prices.stats.min, prices.stats.max) == (90, 200)
        assert {b.value for b in ranked.facet_values(index.kind, "c")} == {
            "cabin",
            "cottage",
        }
        selected = ranked.facet(index.kind.terms(multi=True).select("apartment"))
        apartments = run_async(backend, selected.aexecute())
        assert sorted(hit.id for hit in apartments) == ["2", "4"]
        assert {
            b.value: b.count for b in apartments.facets[index.kind].buckets
        } == counts

    def test_facets_count_pins_once_without_text(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_PINNED, Feature.FACET_RANGES)
        requires(backend, Feature.FACET_HISTOGRAM)
        price = ConformancePlaceIndex.price
        ranked = search.query(Pinned(("3",), Everything()))
        ranges = price.ranges([(None, 100), (100, None)], stats=True)
        for narrowed, counts, highest in (
            (ranked, [1, 3], 200),
            (ranked.filter(price < 180), [1, 2], 150),
        ):
            prices = narrowed.facet(ranges).execute().facets[price]
            assert [bucket.count for bucket in prices.buckets] == counts
            assert prices.stats is not None
            assert (prices.stats.min, prices.stats.max) == (90, highest)
        found = ranked.facet(price.histogram(interval=100)).execute()
        buckets = found.facets[price].buckets
        assert [(b.value, b.count) for b in buckets] == [(0, 1), (100, 2), (200, 1)]

    def test_pinned_documents_lead_without_text(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_PINNED)
        assert search.query(Everything()).execute().total == 4, "like no query"
        results = search.query(Pinned(("3", "2"), Everything())).execute()
        found = [hit.id for hit in results]
        assert found[:2] == ["3", "2"], "a category page's pins, in their order"
        assert sorted(found[2:]) == ["1", "4"]
        assert results.total == 4
        # Pins still have to pass the page's filters.
        filtered = (
            search.query(Pinned(("3", "2"), Everything()))
            .filter(ConformancePlaceIndex.price >= 100)
            .execute()
        )
        found = [hit.id for hit in filtered]
        assert found[0] == "2" and "3" not in found
        assert filtered.total == 3

    def test_pins_may_repeat_and_run_past_a_hundred(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Elasticsearch's pinned query refuses both; a repeat keeps its first place."""
        requires(backend, Feature.RANKING_PINNED)
        repeated = search.query(Pinned(("3", "2", "3"), Everything()))
        assert ids(repeated)[:2] == ["3", "2"]
        many = ("4", *(f"missing-{n}" for n in range(120)))
        assert ids(search.query(Pinned(many, Everything())))[0] == "4"

    def test_pins_of_missing_documents_leave_no_gap(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Typesense keeps a pinned place for an id it doesn't find."""
        requires(backend, Feature.RANKING_PINNED)
        for pins in (("missing", "3", "2"), ("3", "missing", "2")):
            found = ids(search.query(Pinned(pins, Everything())))
            assert found[:2] == ["3", "2"], pins
            assert sorted(found[2:]) == ["1", "4"], pins
            with_text = ids(search.query(Pinned(pins, Match("sea"))))
            assert with_text[:2] == ["3", "2"], pins

    def test_boosts_rank_by_number_and_recency(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST)
        index = ConformancePlaceIndex
        assert ids(search.boost(index.price)) == ["2", "4", "1", "3"]
        assert ids(search.boost(index.price).page(2, size=2)) == ["1", "3"]
        assert run_async(backend, aids(search.boost(index.price))) == [
            "2",
            "4",
            "1",
            "3",
        ]
        newest = search.boost(index.listed, half_life=dt.timedelta(days=30))
        assert ids(newest) == ["4", "3", "2", "1"]
        assert sorted(ids(search.query("sea").boost(index.price, weight=2))) == [
            "1",
            "2",
            "4",
        ]
        hits = search.boost(index.price).execute().hits
        assert hits[0].score is not None and hits[0].score > (hits[-1].score or 0)

    def test_distance_boosts_rank_nearby_places_without_dropping_missing_points(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST)
        index = ConformancePlaceIndex
        origin = GeoPoint(52.37, 4.89)
        ranked = search.boost_distance(
            index.location, origin, half_life_km=35, weight=2
        ).only(index.title)
        results = ranked.execute()
        assert [hit.id for hit in results] == ["1", "3", "2", "4"]
        assert all(hit.doc.location is None for hit in results)
        # Amsterdam, Utrecht and Rotterdam are 0, 34.85 and 57.33 km away.
        assert [hit.score for hit in results] == pytest.approx(
            [3, 2.0029, 1.6426, 1], rel=1e-4
        )
        assert run_async(backend, aids(ranked.page(2, size=2))) == ["2", "4"]
        # At a neighbourhood scale, even the next town can underflow.
        local = search.boost_distance(index.location, origin, half_life_km=0.01)
        assert [hit.score for hit in local.execute()] == pytest.approx(
            [2, 1, 1, 1], rel=1e-3
        )

    def test_distance_boosts_multiply_text_relevance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.TEXT_MATCH)
        query = search.query("sea")
        plain = {hit.id: hit.score or 0 for hit in query.execute()}
        ranked = query.boost_distance(
            ConformancePlaceIndex.location, GeoPoint(52.37, 4.89), half_life_km=35
        )
        scores = {hit.id: hit.score for hit in ranked.execute()}
        assert scores == pytest.approx(
            {"1": plain["1"] * 2, "2": plain["2"] * 1.3213, "4": plain["4"]},
            rel=1e-3,
        )

    def test_distance_lifts_add_to_numbers_before_conditions_and_respect_pins(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.RANKING_PINNED)
        index = ConformancePlaceIndex
        ranked = (
            search.query(Pinned(("4",), Everything()))
            .boost_distance(index.location, GeoPoint(52.37, 4.89), half_life_km=35)
            .boost(index.price)
            .boost_if(index.kind == "cottage", factor=2)
        )
        results = ranked.execute()
        assert [hit.id for hit in results] == ["4", "1", "2", "3"]
        assert results.hits[1].score == pytest.approx(
            2 * (1 + 1 + math.log1p(120)), rel=1e-4
        )

    def test_conditions_promote_and_demote_without_leaving_out(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST)
        index = ConformancePlaceIndex
        cabins = search.boost_if(index.kind == "cabin", factor=2)
        results = cabins.execute()
        assert results.total == 4
        assert [hit.score for hit in results.hits] == [2, 1, 1, 1]
        assert results.hits[0].id == "3"
        gardens = cabins.boost_if(index.amenities == "garden", factor=3)
        assert ids(gardens)[:2] == ["3", "1"], "factors multiply: 6, 3, 1, 1"
        assert ids(gardens.page(2, size=1)) == ["1"]
        assert run_async(backend, aids(gardens.page(1, size=2))) == ["3", "1"]
        demoted = search.boost_if(index.kind == "apartment", factor=0.5)
        assert sorted(ids(demoted)[2:]) == ["2", "4"]
        dear = search.boost_if(
            (index.price > 100) & ~(index.kind == "cottage"), factor=2
        )
        assert sorted(ids(dear)[:2]) == ["2", "4"]
        # With a boost by value, whose order alone is 2, 4, 1, 3.
        both = search.boost(index.price).boost_if(index.price < 100, factor=10)
        assert ids(both) == ["3", "2", "4", "1"]

    def test_conditions_multiply_the_relevance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        plain = {hit.id: hit.score or 0 for hit in search.query("sea").execute()}
        condition = index.listed >= dt.date(2026, 2, 1)
        found = search.query("sea").boost_if(condition, factor=0.25).execute()
        assert {hit.id for hit in found} == set(plain)
        for hit in found:
            factor = 1 if hit.id == "1" else 0.25
            assert hit.score == pytest.approx(plain[hit.id] * factor, rel=1e-3)

    def test_pinned_documents_keep_their_places_when_boosted(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.RANKING_PINNED)
        index = ConformancePlaceIndex
        for query in (Everything(), Match("sea")):
            pinned = search.query(Pinned(("3", "2"), query))
            boosted = pinned.boost(index.price).boost_if(
                index.kind == "apartment", factor=500
            )
            assert ids(boosted) == ["3", "2", "4", "1"]
            for _ in range(4):
                boosted = boosted.boost_if(index.price == 150, factor=1000)
            assert ids(boosted) == ["3", "2", "4", "1"], "whatever the factors are"
            demoted = pinned.boost_if(index.kind == "cabin", factor=0.001)
            assert ids(demoted)[:2] == ["3", "2"]

    def test_conditions_order_the_nearest_within_the_filters(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.VECTOR_NEAREST)
        index = ConformancePlaceIndex
        nearest = search.query(index.embedding.nearest((1, 0, 0), k=2))
        # 1 and 4 are nearest; 3 is boosted, but isn't one of them.
        boosted = nearest.boost_if(index.price == 150, factor=5).boost_if(
            index.kind == "cabin", factor=100
        )
        assert ids(boosted) == ["4", "1"]
        assert ids(boosted.filter(index.price != 150)) == ["1", "2"]

    def test_conditions_on_one_element_of_a_nested_field(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants
        red_and_medium = variants.match(
            (variants.color == "red") & (variants.size == "M")
        )
        found = products.boost_if(~red_and_medium, factor=0.5).execute()
        assert found.hits[0].id == "1"
        assert found.total == 3

    def test_cursors_walk_a_conditional_order(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.PAGINATION_CURSOR_BY_RELEVANCE)
        index = ConformancePlaceIndex
        for text in ("sea", None):
            ranked = search.query(text).boost_if(index.kind == "apartment", factor=1.7)
            walked, page = [], ranked.page(1, size=1).execute()
            while page.hits:
                walked += [hit.id for hit in page]
                if page.next_cursor is None:
                    break
                page = ranked.page(1, size=1).after(page.next_cursor).execute()
            assert walked == ids(ranked)
