import datetime as dt

import pytest

import django_sift as sift
from django_sift.core.testing import BackendConformance, ConformancePlaceIndex


class TestMemoryBackend(BackendConformance):
    @pytest.fixture
    def alias(self) -> str:
        return "default"

    def test_scores_are_weighted_term_counts(self, search):
        index = ConformancePlaceIndex
        results = search.query(
            "sea", fields=[index.title, index.body.boosted(10)]
        ).execute()
        assert {hit.id: hit.score for hit in results} == {
            "4": 11.0,
            "1": 10.0,
            "2": 10.0,
        }

    def test_weekly_histogram_starts_on_monday(self, search):
        index = ConformancePlaceIndex
        results = search.facet(
            index.listed.histogram(interval=sift.CalendarInterval.WEEK)
        ).execute()
        weeks = [b.value for b in results.facets[index.listed].buckets]
        assert weeks[0] == dt.date(2026, 1, 5)
        assert all(week.weekday() == 0 for week in weeks)

    def test_features_as_data(self, backend):
        features = backend.features.as_dict()
        assert features["text"]["fuzzy"] is None
        assert features["facets"]["disjunctive"] is sift.Support.NATIVE
