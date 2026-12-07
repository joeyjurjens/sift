"""Histograms on engines sift sends each bucket's bounds to."""

import pytest

from python_sift.backends.base.histograms import MAX_BUCKETS
from python_sift.backends.hosted.numbers import histogram_buckets
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.facets import HistogramFacet
from python_sift.schema.fields import FloatField


def test_bucket_edges_come_out_as_written():
    facet = HistogramFacet("rating", interval=0.1)
    buckets = histogram_buckets(FloatField(), facet, 0.05, 0.45, backend="engine")
    assert [bucket.key for bucket in buckets] == [0.0, 0.1, 0.2, 0.3, 0.4]
    assert buckets[3].lower == 0.3 and buckets[3].upper == 0.4


def test_too_many_buckets_are_refused_before_building_them():
    facet = HistogramFacet("rating", interval=0.001)
    with pytest.raises(UnsupportedFeature, match=f"more than {MAX_BUCKETS}"):
        histogram_buckets(FloatField(), facet, 0, 1e12, backend="engine")
