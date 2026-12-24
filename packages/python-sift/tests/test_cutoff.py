from dataclasses import replace

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Limits
from python_sift.cutoff import cutoff
from python_sift.testing import PLACES
from python_sift.testing import ConformancePlaceIndex as Place


@pytest.fixture
def ranked():
    indexing.update(Place, PLACES)
    return Place.search().boost_if(Place.kind == "apartment", factor=5)


def test_pins_neither_set_the_bar_nor_get_dropped(ranked):
    pinned = ranked.query(sift.Pinned(("3",), sift.Everything()))
    assert [h.id for h in cutoff(pinned, minimum=6)] == ["3"]
    kept = cutoff(pinned, fraction=1)
    assert kept.hits[0].id == "3" and {h.id for h in kept} == {"2", "3", "4"}
    assert kept.next_cursor is None


def test_cutoff_counts_alternative_selections_and_range_stats(ranked):
    kinds = Place.kind.terms(multi=True).select("cottage")
    result = cutoff(ranked.facet(kinds, Place.price.stats()), minimum=2)
    assert result.total == 0
    assert [
        (b.value, b.count, b.selected) for b in result.facets[Place.kind].buckets
    ] == [("apartment", 2, False), ("cottage", 0, True)]
    assert result.facets[Place.price].stats == sift.Stats(None, None)


def test_cutoff_refuses_incomplete_scores_and_invalid_inputs(ranked, monkeypatch):
    for options in ({"minimum": float("nan")}, {"fraction": -0.5}, {"fraction": 1.1}):
        with pytest.raises(ValueError):
            cutoff(ranked, **options)
    with pytest.raises(sift.InvalidSearch):
        cutoff(Place.search(), fraction=0.5)
    with pytest.raises(sift.InvalidSearch):
        cutoff(ranked.snapshot(), minimum=2)
    backend = ranked.get_backend()
    monkeypatch.setattr(
        backend,
        "features",
        replace(backend.features, limits=Limits(max_total_hits=3)),
    )
    with pytest.raises(sift.UnsupportedFeature, match="over 3 matches"):
        cutoff(ranked, minimum=2)
