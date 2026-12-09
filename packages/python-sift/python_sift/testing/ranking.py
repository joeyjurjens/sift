"""Ranking: pinned documents and boosts."""

import asyncio
import datetime as dt

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.nodes import Everything, Match, Pinned
from python_sift.query.search import Search
from python_sift.testing.base import ConformanceBase, aids, ids, requires
from python_sift.testing.documents import ConformancePlaceIndex


class RankingConformance(ConformanceBase):
    def test_pinned_documents_lead_even_without_matching(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_PINNED, Feature.TEXT_MATCH)
        results = search.query(Pinned(("3", "2"), Match("sea"))).execute()
        found = [hit.id for hit in results]
        assert found[:2] == ["3", "2"], "pinned, in their order; 3 doesn't match 'sea'"
        assert sorted(found[2:]) == ["1", "4"]
        assert results.total == 4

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
        assert asyncio.run(aids(search.boost(index.price))) == ["2", "4", "1", "3"]
        newest = search.boost(index.listed, half_life=dt.timedelta(days=30))
        assert ids(newest) == ["4", "3", "2", "1"]
        assert sorted(ids(search.query("sea").boost(index.price, weight=2))) == [
            "1",
            "2",
            "4",
        ]
        hits = search.boost(index.price).execute().hits
        assert hits[0].score is not None and hits[0].score > (hits[-1].score or 0)
