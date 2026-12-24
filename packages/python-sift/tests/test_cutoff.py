from dataclasses import replace
from decimal import Decimal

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


def scored(monkeypatch, scores):
    """Every place, with the engine's scores replaced by ``scores``."""
    indexing.update(Place, PLACES)
    search = Place.search(sift.Everything())
    backend = search.get_backend()
    execute = backend._execute

    def rescored(index, spec):
        found = execute(index, spec)
        hits = [replace(hit, score=scores[hit.id]) for hit in found]
        hits.sort(key=lambda hit: scores[hit.id], reverse=True)
        return replace(found, hits=tuple(hits))

    monkeypatch.setattr(backend, "_execute", rescored)
    return search


def test_only_the_thresholds_given_drop_negative_scores(monkeypatch):
    search = scored(monkeypatch, {"1": 2.0, "2": 0.0, "3": -1.0, "4": -3.0})

    def kept(**options):
        return [hit.id for hit in cutoff(search, **options)]

    assert kept() == ["1", "2", "3", "4"]
    assert kept(minimum=0) == ["1", "2"]
    assert kept(minimum=-1) == ["1", "2", "3"]
    assert kept(fraction=0) == ["1", "2"]
    assert kept(minimum=-1, fraction=1) == ["1"]


def test_a_fraction_of_a_negative_best_score_reaches_below_it(monkeypatch):
    search = scored(monkeypatch, {"1": -4.0, "2": -4.0, "3": -5.0, "4": -8.0})

    def kept(**options):
        return [hit.id for hit in cutoff(search, **options)]

    assert kept(fraction=1) == ["1", "2"]
    assert kept(fraction=0.75) == ["1", "2", "3"]
    assert kept(fraction=0) == ["1", "2", "3", "4"]
    assert kept(fraction=0, minimum=-5) == ["1", "2", "3"]


class Offer(sift.Object):
    seller = sift.KeywordField(facetable=True)
    price = sift.DecimalField(filterable=True, facetable=True)


class OfferedIndex(sift.Index):
    title = sift.TextField()
    rating = sift.FloatField(facetable=True)
    price = sift.DecimalField(filterable=True, facetable=True)
    offers = sift.NestedField(Offer)

    class Meta:
        name = "cutoff_offered"


@pytest.fixture
def offered():
    prices = {"a": ["0.30", "0.75"], "b": ["0.35"], "c": ["-0.05"]}
    rows = [
        {
            "id": doc_id,
            "title": "lamp",
            "price": Decimal(own[0]),
            "rating": float(own[0]),
            "offers": [{"seller": "x", "price": Decimal(price)} for price in own],
        }
        for doc_id, own in prices.items()
    ]
    indexing.update(OfferedIndex, rows)
    return OfferedIndex.search("lamp")


def test_float_histograms_include_values_on_the_lower_boundary(offered):
    faceted = offered.facet(OfferedIndex.rating.histogram(interval=0.1))
    for found in (faceted.execute(), cutoff(faceted)):
        buckets = found.facets[OfferedIndex.rating].buckets
        assert [(b.value, b.count) for b in buckets] == [(-0.1, 1), (0.3, 2)]


def test_decimal_histograms_take_a_float_interval(offered):
    faceted = offered.facet(OfferedIndex.price.histogram(interval=0.1))
    for found in (faceted.execute(), cutoff(faceted)):
        buckets = found.facets[OfferedIndex.price].buckets
        assert [(b.value, b.count) for b in buckets] == [
            (Decimal("-0.1"), 1),
            (Decimal("0.3"), 2),
        ]
        assert all(isinstance(b.value, Decimal) for b in buckets)


def test_cutoff_asks_for_the_elements_nested_facets_are_read_from(offered, monkeypatch):
    backend = offered.get_backend()
    execute = backend._execute

    def only_requested(index, spec):
        """As the hosted engines answer: just the fields asked for, with a
        nested field's sub-fields derived from its elements."""
        found = execute(index, spec)
        hits = []
        for hit in found:
            data = {
                name: value
                for name, value in hit.doc._data.items()
                if name in spec.fields
            }
            index._objects["offers"].derive(data)
            hits.append(replace(hit, doc=index(data, id=hit.id)))
        return replace(found, hits=tuple(hits))

    monkeypatch.setattr(backend, "_execute", only_requested)
    offers = OfferedIndex.offers
    found = cutoff(
        offered.only(OfferedIndex.title).facet(
            offers.seller.terms(), offers.price.histogram(interval=0.5)
        )
    )
    assert [(b.value, b.count) for b in found.facets[offers.seller].buckets] == [
        ("x", 3)
    ]
    assert [(b.value, b.count) for b in found.facets[offers.price].buckets] == [
        (Decimal("-0.5"), 1),
        (Decimal(0), 2),
        (Decimal("0.5"), 1),
    ]
    assert all(hit.doc.offers == [] for hit in found)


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
