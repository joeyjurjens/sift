"""Ranking: pinned documents, boosts and conditions."""

import datetime as dt
import math
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import ClassVar

import pytest

from python_sift.backends.base import lifts
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Support
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import ranking_rules, rewrite
from python_sift.query.multi import MultiSearch
from python_sift.query.nodes import (
    DocumentIds,
    Everything,
    Match,
    Node,
    Operator,
    Pinned,
)
from python_sift.query.ranking import AnyBoost, ConditionalBoost
from python_sift.query.search import Search, SearchSpec
from python_sift.query.sorting import score
from python_sift.schema import popularity
from python_sift.schema.fields import (
    DateTimeField,
    GeoPoint,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
    VectorField,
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
    CODED,
    ConformanceCodedIndex,
    ConformancePlaceIndex,
    ConformanceProductIndex,
)
from python_sift.text.normalizers import Normalizer


class RankingConformance(ConformanceBase):
    def test_value_boosts_handle_missing_negative_future_and_old_values(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.RANKING_BOOST_SCORE)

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

    def test_exact_boost_follows_the_query_and_normalizes_the_title(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.TEXT_MATCH)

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
        if not backend.features.has(Feature.RANKING_BOOST_SCORE):
            return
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
        if not backend.features.has(Feature.RANKING_BOOST_SCORE):
            return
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
        assert run_async(backend, aids(ranked.page(2, size=2))) == ["2", "4"]
        if not backend.features.has(Feature.RANKING_BOOST_SCORE):
            return
        # Amsterdam, Utrecht and Rotterdam are 0, 34.85 and 57.33 km away.
        assert [hit.score for hit in results] == pytest.approx(
            [3, 2.0029, 1.6426, 1], rel=1e-4
        )
        # At a neighbourhood scale, even the next town can underflow.
        local = search.boost_distance(index.location, origin, half_life_km=0.01)
        assert [hit.score for hit in local.execute()] == pytest.approx(
            [2, 1, 1, 1], rel=1e-3
        )

    def test_distance_boosts_multiply_text_relevance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST,
            Feature.RANKING_BOOST_SCORE,
            Feature.TEXT_MATCH,
        )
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
        requires(
            backend,
            Feature.RANKING_BOOST,
            Feature.RANKING_BOOST_IF,
            Feature.RANKING_BOOST_SCORE,
            Feature.RANKING_PINNED,
        )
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
        requires(backend, Feature.RANKING_BOOST_IF)
        index = ConformancePlaceIndex
        cabins = search.boost_if(index.kind == "cabin", factor=2)
        results = cabins.execute()
        assert results.total == 4
        if backend.features.has(Feature.RANKING_BOOST_SCORE):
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
        if not backend.features.has(Feature.RANKING_BOOST):
            return
        # With a boost by value, whose order alone is 2, 4, 1, 3.
        both = search.boost(index.price).boost_if(index.price < 100, factor=10)
        assert ids(both) == ["3", "2", "4", "1"]

    def test_conditions_multiply_the_relevance(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST_IF,
            Feature.RANKING_BOOST_SCORE,
            Feature.TEXT_MATCH,
        )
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
        requires(backend, Feature.RANKING_BOOST_IF, Feature.RANKING_PINNED)
        index = ConformancePlaceIndex
        for query in (Everything(), Match("sea")):
            pinned = search.query(Pinned(("3", "2"), query))
            boosted = pinned.boost_if(index.kind == "apartment", factor=500)
            if backend.features.has(Feature.RANKING_BOOST):
                boosted = boosted.boost(index.price)
            assert ids(boosted) == ["3", "2", "4", "1"]
            for _ in range(4):
                boosted = boosted.boost_if(index.price == 150, factor=1000)
            assert ids(boosted) == ["3", "2", "4", "1"], "whatever the factors are"
            demoted = pinned.boost_if(index.kind == "cabin", factor=0.001)
            assert ids(demoted)[:2] == ["3", "2"]

    def test_conditions_order_the_nearest_within_the_filters(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.VECTOR_NEAREST)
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
        requires(backend, Feature.RANKING_BOOST_IF, Feature.FILTER_NESTED)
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
        requires(
            backend, Feature.RANKING_BOOST_IF, Feature.PAGINATION_CURSOR_BY_RELEVANCE
        )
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

    def test_every_combination_of_conditions_gets_its_own_factor(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF)
        search = loaded.ensure(backend, Goods, GOODS)
        factors = dict(zip(FLAGS, (2, 3.5, 0.1, 40, 0.7), strict=True))
        ranked = search
        for flag, factor in factors.items():
            ranked = ranked.boost_if(Goods.flags == flag, factor=factor)

        def product(doc_id: str) -> float:
            flags = [flag for n, flag in enumerate(FLAGS) if int(doc_id) >> n & 1]
            return round(math.prod(factors[flag] for flag in flags), 9)

        for text in (None, "lamp"):
            found = ranked.query(text).page(1, size=len(GOODS)).execute()
            assert found.total == len(found) == len(GOODS)
            order = [product(hit.id) for hit in found]
            assert order == sorted(order, reverse=True)
            pages = [ids(ranked.query(text).page(n, size=5)) for n in range(1, 8)]
            assert [key for page in pages for key in page] == [h.id for h in found]
        assert ids(ranked.page(2, size=5)) == run_async(
            backend, aids(ranked.page(2, size=5))
        )

    def test_a_condition_boosts_the_documents_its_filter_finds(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF)
        search = loaded.ensure(backend, Goods, GOODS).page(1, size=len(GOODS))
        for condition in (
            Goods.size >= 1,
            ~(Goods.size >= 1),
            Goods.size != 1,
            ~(Goods.flags == "new") & (Goods.price < 9) | (Goods.size == 2),
        ):
            for factor in (9, 0.1):
                promoted = ids(search.boost_if(condition, factor=factor))
                lead = promoted if factor > 1 else promoted[::-1]
                matching = set(ids(search.filter(condition)))
                assert set(lead[: len(matching)]) == matching
                assert len(promoted) == len(GOODS)

    def test_boosts_change_neither_counts_nor_highlights(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST_IF,
            Feature.TEXT_MATCH,
            Feature.FACET_DISJUNCTIVE,
            Feature.FACET_RANGES,
            Feature.FACET_HISTOGRAM,
            Feature.RESULTS_HIGHLIGHT,
        )
        search = loaded.ensure(backend, Goods, GOODS)
        condition = Goods.flags == "new"
        for text in (None, "lamp"):
            plain = search.query(text).facet(
                Goods.flags.terms(multi=True).select("sale"),
                Goods.shelf.terms(),
                Goods.size.ranges([(None, 1), (1, None)], multi=True, stats=True),
                Goods.price.histogram(interval=10),
            )
            if text:
                plain = plain.highlight(Goods.title)
            boosted = plain.boost_if(condition, factor=5)
            before, after = plain.execute(), boosted.execute()
            assert after.total == before.total == len(GOODS) // 2
            assert after.total_is_exact
            assert after.facets == before.facets
            assert after.hits[0].highlights == before.hits[0].highlights
            assert run_async(backend, boosted.aexecute()).facets == before.facets
            lead = ids(boosted.page(1, size=len(GOODS) // 4))
            assert all(int(key) >> FLAGS.index("new") & 1 for key in lead)
            found = boosted.facet_values(Goods.shelf, "to")
            assert found == plain.facet_values(Goods.shelf, "to") != []

    def test_groups_are_led_by_their_best_boosted_hit(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST_IF,
            Feature.RESULTS_COLLAPSE,
            Feature.TEXT_MATCH,
        )
        search = loaded.ensure(backend, Goods, GOODS)
        shelves = {str(row["id"]): row["shelf"] for row in GOODS}
        for text in (None, "lamp"):
            ranked = search.query(text).boost_if(Goods.price == 30, factor=6)
            ranked = ranked.boost_if(Goods.price == 7, factor=3)
            best: dict[object, str] = {}
            for key in ids(ranked.page(1, size=len(GOODS))):
                best.setdefault(shelves[key], key)
            groups = ranked.collapse(Goods.shelf).facet(Goods.shelf.terms())
            found = groups.execute()
            assert [hit.id for hit in found][:2] == ["30", "7"]
            assert {shelves[hit.id] for hit in found} == set(best)
            assert found.total == len(best) == 3
            assert sum(b.count for b in found.facets[Goods.shelf].buckets) == len(GOODS)

    def test_a_field_order_ignores_boosts(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        for text in (None, "sea"):
            plain = search.query(text).order_by(index.price.asc())
            boosted = plain.boost_if(index.kind == "apartment", factor=50)
            assert ids(boosted) == ids(plain)
            walked = [hit.id for hit in boosted.scan(size=1)]
            assert walked == ids(plain)
        if not backend.features.has(Feature.RANKING_BOOST_SCORE):
            return
        # Relevance decides between equal values, and boosts are part of it.
        tied = search.query("sea").order_by(index.kind.asc(), score.desc())
        for first, second in (("4", "2"), ("2", "4")):
            ranked = tied.boost_if(DocumentIds((first,)), factor=1000)
            assert ids(ranked) == [first, second, "1"]

    def test_whole_codes_stay_above_boosted_words(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST_IF,
            Feature.TEXT_KEYWORD_VALUES,
            Feature.FACET_TERMS,
        )
        search = loaded.ensure(backend, ConformanceCodedIndex, CODED)
        typed = search.query("221-24", profile="typing")
        assert set(ids(typed)) >= {"clamp", "long"}
        condition = DocumentIds(("long",))
        assert ids(typed.boost_if(condition, factor=2))[0] == "long"
        assert ids(typed.boost_if(condition, factor=0.5))[0] == "clamp"
        exact = search.query("221-2411").boost_if(DocumentIds(("kit",)), factor=1.5)
        assert ids(exact)[0] == "clamp"
        assert exact.execute().total == search.query("221-2411").execute().total

    def test_boosts_follow_dropped_words_and_hidden_documents(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.TEXT_RELAX)
        relaxed = Match(
            "sea zeppelin",
            fields=(ConformancePlaceIndex.body.boosted(1),),
            operator=Operator.AND,
            relax=True,
        )
        found = search.query(relaxed).exclude(DocumentIds(("4",)))
        for lead, other in (("1", "2"), ("2", "1")):
            ranked = found.boost_if(DocumentIds((lead,)), factor=1000)
            assert ids(ranked) == [lead, other]

    def test_boosted_searches_fuse_with_vectors_and_other_searches(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.VECTOR_HYBRID)
        index = ConformancePlaceIndex
        condition = DocumentIds(("2",))
        text = search.query("sea", fields=[index.body])
        mixed = text.hybrid("sea", index.embedding.nearest((1, 0, 0), k=3))
        boosted = mixed.boost_if(condition, factor=1000)
        assert boosted.execute().hits[0].id == "2"
        assert boosted.execute().total == mixed.execute().total
        assert run_async(backend, aids(boosted)) == ids(boosted)
        both = MultiSearch((text.boost_if(condition, factor=1000), text))
        assert both.execute().hits[0].id == "2"
        assert both.execute().total == 6

    def test_counts_within_one_element_ignore_boosts(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(
            backend,
            Feature.RANKING_BOOST_IF,
            Feature.FILTER_NESTED,
            Feature.FACET_DISJUNCTIVE,
        )
        variants = ConformanceProductIndex.variants
        picked = products.pick_within(variants).facet(
            variants.color.terms(multi=True).select("red"), variants.size.terms()
        )
        red_small = variants.match((variants.color == "red") & (variants.size == "S"))
        boosted = picked.boost_if(red_small, factor=4)
        assert ids(boosted) == ["2", "1"]
        assert boosted.execute().facets == picked.execute().facets

    def test_more_conditions_than_the_engine_takes_are_refused(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF)
        most = backend.features.limits.max_boost_conditions
        ranked = search
        for price in range(most or 12):
            ranked = ranked.boost_if(ConformancePlaceIndex.price == price, factor=2)
        assert ranked.execute().total == 4
        assert backend.can_boost(ConformancePlaceIndex, ranked.spec)
        # The same condition again takes no more room.
        again = ranked.boost_if(ConformancePlaceIndex.price == 0, factor=3)
        assert again.execute().total == 4
        if most is not None:
            more = ranked.boost_if(ConformancePlaceIndex.price == most, factor=2)
            assert not backend.can_boost(ConformancePlaceIndex, more.spec)
            with pytest.raises(UnsupportedFeature, match="conditions in one search"):
                more.execute()

    def test_popularity_only_orders_equal_matches(
        self, backend: BaseBackend, loaded: Loaded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        if backend.family != "meilisearch":
            # There it's in the index's ranking rules instead.
            requires(backend, Feature.RANKING_BOOST)
        scores = {"low": 0.1, "high": 0.9, "loose": 1.0}
        monkeypatch.setattr(
            popularity, "source", lambda index, keys: {k: scores[k] for k in keys}
        )
        search = loaded.ensure(
            backend,
            PopularGoods,
            [
                {"id": "low", "title": "Red desk lamp", "note": "", "kind": "a"},
                {"id": "high", "title": "Red desk lamp", "note": "", "kind": "b"},
                {
                    "id": "loose",
                    "title": "Garden table",
                    "note": "Comes with a red desk lamp",
                    "kind": "a",
                },
            ],
        )
        typed = search.query("red desk lamp")
        assert ids(typed) == ["high", "low", "loose"]
        assert run_async(backend, aids(typed)) == ["high", "low", "loose"]
        if not backend.features.has(Feature.RANKING_BOOST_IF):
            return
        # Within what a condition boosts alike, popularity still decides.
        both = typed.boost_if(DocumentIds(("low", "high")), factor=2)
        assert ids(both) == ["high", "low", "loose"]
        assert ids(typed.boost_if(PopularGoods.kind == "a", factor=3))[0] == "low"
        for number in (1, 2, 3):
            browsed = search.boost_if(PopularGoods.kind == "b", factor=3)
            whole = browsed.execute()
            assert whole.hits[0].id == "high" and whole.total == 3
            page = browsed.page(number, size=1)
            assert ids(page) == [whole.hits[number - 1].id]

    @pytest.fixture
    def refused_rule(self) -> Iterator[AnyBoost]:
        """A boost sift adds to every search it ranks, which no engine takes."""
        boost = ConditionalBoost(Elsewhere(), 3)

        def add(index: type[Index], spec: SearchSpec, _: BaseBackend) -> SearchSpec:
            return spec.lifted(boost) if ranking_rules.ranks(spec) else spec

        registered = list(rewrite.rewriters)
        rewrite.register_rewriter(add)
        yield boost
        rewrite.rewriters[:] = registered

    def test_a_refused_rule_never_fails_a_search(
        self,
        backend: BaseBackend,
        search: Search[ConformancePlaceIndex],
        refused_rule: AnyBoost,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        searches = {
            "text": search.query("sea"),
            "everything": search,
            "facets": search.query("sea").facet(index.kind.terms()),
            "pins": search.query(Pinned(("3",), Match("sea"))),
        }
        if backend.features.has(Feature.RESULTS_COLLAPSE):
            searches["groups"] = search.query("sea").collapse(index.kind)
        if backend.features.has(Feature.VECTOR_HYBRID):
            near = index.embedding.nearest((1, 0, 0), k=2)
            searches["hybrid"] = search.query("sea").hybrid("sea", near)
        backend.lift_memory = lifts.Memory()
        for name, ranked in searches.items():
            plain, found = ranked.without_rewrites().execute(), ranked.execute()
            assert [hit.id for hit in found] == [hit.id for hit in plain], name
            assert (found.total, found.facets) == (plain.total, plain.facets), name
            assert not found.spec.boosts and not found.spec.lifts, name
            assert run_async(backend, aids(ranked)) == [hit.id for hit in plain]
            pages = [ids(ranked.page(number, size=1)) for number in (1, 2)]
            assert pages == [[hit.id] for hit in plain.hits[:2]], name
        assert len(caplog.records) == 1, "said once, not for every search"
        both = MultiSearch((searches["text"], searches["everything"]))
        assert both.page(2, size=3).execute().total == 7
        kinds = searches["text"].facet_values(index.kind, "a")
        assert [(b.value, b.count) for b in kinds] == [("apartment", 2)]
        if backend.features.has(Feature.PAGINATION_CURSOR_BY_RELEVANCE):
            for name in ("text", "everything"):
                walked = [hit.id for hit in searches[name].scan(size=1)]
                assert sorted(walked) == sorted(ids(searches[name])), name
        # What the caller asks for is still refused.
        own = replace(search.spec, boosts=(refused_rule,))
        with pytest.raises(UnsupportedFeature, match="Elsewhere"):
            backend.execute(index, own)

    def test_rules_and_curations_may_start_and_end_between_pages(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.PAGINATION_CURSOR)
        requires(backend, Feature.RANKING_PINNED)
        index = ConformancePlaceIndex
        cabin = ConditionalBoost(index.kind == "cabin", 3)
        demoted = ConditionalBoost(index.kind == "cabin", 0.5)
        active: list[AnyBoost | Pinned] = []

        def add(_: type[Index], spec: SearchSpec, __: BaseBackend) -> SearchSpec:
            for rule in active:
                if isinstance(rule, Pinned):
                    query = spec.query if spec.query is not None else Everything()
                    spec = replace(spec, query=Pinned(rule.ids, query))
                elif ranking_rules.ranks(spec):
                    spec = spec.lifted(rule)
            return spec

        # Cursors that hold a score, not a place in the results.
        follows = (
            backend.features.support(Feature.PAGINATION_CURSOR_BY_RELEVANCE)
            is Support.NATIVE
        )
        states: list[list[AnyBoost | Pinned]] = [
            [],
            [cabin],
            [demoted],
            [Pinned(("2",), Everything())],
            [cabin, Pinned(("2",), Everything())],
        ]
        orders = [search, search.order_by(index.price.asc()), search.query("sea")]
        registered = list(rewrite.rewriters)
        rewrite.register_rewriter(add)
        try:
            for ranked in orders:
                everything = set(ids(ranked))
                for before in states:
                    for after in states:
                        active[:] = before
                        first = ranked.page(1, size=2).execute()
                        active[:] = after
                        seen, page = [hit.id for hit in first], first
                        while page.next_cursor is not None:
                            following = ranked.page(1, size=2).after(page.next_cursor)
                            page = following.execute()
                            seen += [hit.id for hit in page]
                            assert len(seen) < 20, "it comes to an end"
                        assert (
                            run_async(
                                backend,
                                aids(ranked.page(1, size=2).after(first.next_cursor)),
                            )
                            == seen[2:4]
                        )
                        if before == after:
                            assert len(seen) == len(set(seen))
                        pinned = any(isinstance(rule, Pinned) for rule in after)
                        if follows and before == [cabin] and not pinned:
                            assert everything <= set(seen), (before, after)
                active.clear()
            if follows:
                active[:] = [cabin]
                first = search.page(1, size=2).execute()
                assert [hit.id for hit in first] == ["3", "1"]
                active.clear()
                # From the last hit on in the plain order, where 3 has a place
                # of its own again.
                rest = search.page(1, size=2).after(first.next_cursor).execute()
                assert [hit.id for hit in rest] == ["2", "3"]
                last = search.page(1, size=2).after(rest.next_cursor).execute()
                assert [hit.id for hit in last] == ["4"]
        finally:
            rewrite.rewriters[:] = registered

    def test_numbers_no_field_can_hold_are_only_out_of_range(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        price = ConformancePlaceIndex.price
        for huge in (2**63 - 1, -(2**63)):
            everything = price < huge if huge > 0 else price > huge
            assert search.filter(everything).execute().total == 4, huge
            assert search.exclude(everything).execute().total == 0, huge
            assert search.filter(price == huge).execute().total == 0, huge

    def test_boosts_never_change_which_neighbours_are_nearest(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RANKING_BOOST_IF, Feature.VECTOR_NEAREST)

        class Points(Index):
            title = TextField(searchable=True)
            place = IntegerField(filterable=True)
            at = VectorField(dims=2)

            class Meta:
                name = "sift_boosted_points"

        rows = [
            {
                "id": n,
                "title": "far point" if n % 3 else "point",
                "place": n,
                "at": (math.cos(n / 400), math.sin(n / 400)),
            }
            for n in range(600)
        ]
        search = loaded.ensure(backend, Points, rows).page(1, size=100)
        for origin, k in ((0, 5), (300, 40), (599, 100)):
            near = Points.at.nearest(
                (math.cos(origin / 400), math.sin(origin / 400)), k=k
            )
            nearest = search.query(near)
            boosted = nearest.boost_if(Points.place > origin, factor=9).boost_if(
                Points.place == 450, factor=50
            )
            found = boosted.execute()
            assert {hit.id for hit in found} == set(ids(nearest))
            assert found.total == nearest.execute().total == k
            if not backend.features.has(Feature.VECTOR_HYBRID):
                continue
            mixed = search.query("point").hybrid("point", near)
            lifted = mixed.boost_if(Points.place > 500, factor=9)
            assert lifted.execute().total == mixed.execute().total


@dataclass(frozen=True)
class Elsewhere(Node):
    """A condition of an engine that isn't any of these."""

    family: ClassVar[str | None] = "elsewhere"


FLAGS = ("sale", "new", "last", "gift", "used")


class Goods(Index):
    """A document for every combination of five flags."""

    title = TextField(searchable=True)
    flags = ListField(KeywordField(), filterable=True, facetable=True)
    size = IntegerField(filterable=True, facetable=True, null=True)
    price = IntegerField(filterable=True, facetable=True)
    shelf = KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "sift_boosted_goods"


GOODS = [
    {
        "id": number,
        "title": "Desk lamp",
        "flags": [flag for n, flag in enumerate(FLAGS) if number >> n & 1],
        "size": None if number % 3 == 0 else number % 3,
        "price": number,
        "shelf": ("top", "bottom", "middle")[number % 3],
    }
    for number in range(2 ** len(FLAGS))
]


class PopularGoods(Index):
    title = TextField(searchable=True, boost=5)
    note = TextField(searchable=True)
    kind = KeywordField(filterable=True)
    popularity = popularity.PopularityField()

    class Meta:
        name = "sift_popular_goods"
