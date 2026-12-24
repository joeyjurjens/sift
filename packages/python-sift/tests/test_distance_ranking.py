"""Distance as a contribution to relevance, not a filter or a sort."""

import asyncio
import math
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.opensearch import OpenSearchBackend
from python_sift.backends.postgres import PostgresBackend
from python_sift.backends.solr import SolrBackend
from python_sift.exceptions import FieldError


class StationIndex(sift.Index):
    title = sift.TextField()
    platform = sift.GeoPointField(null=True, filterable=True)
    entrance = sift.GeoPointField(
        filterable=True, translate=sift.Translate(("en", "nl"))
    )
    office = sift.GeoPointField()
    stops = sift.ListField(sift.GeoPointField(), filterable=True)

    class Meta:
        name = "stations"


ORIGIN = sift.GeoPoint(0, 179)


def test_distance_lift_at_the_opposite_side_of_the_earth() -> None:
    origin: Any = (Decimal("66.067"), Decimal("40.59225"))
    search = StationIndex.search().boost_distance(
        StationIndex.platform, sift.GeoPoint(*origin), half_life_km=math.pi * 6371
    )
    point = sift.GeoPoint(-66.06699999, -139.40775)
    indexing.update(
        StationIndex,
        [
            {
                "id": 1,
                "platform": point,
                "title": "far",
                "office": ORIGIN,
                "entrance_en": ORIGIN,
                "entrance_nl": ORIGIN,
            }
        ],
    )
    assert search.execute().hits[0].score == pytest.approx(1.5)


def test_distance_weight_is_bounded() -> None:
    with pytest.raises(ValueError, match="weight"):
        StationIndex.search().boost_distance(
            StationIndex.platform, ORIGIN, half_life_km=1, weight=1001
        )


@pytest.mark.parametrize("value", [0, -1, True, math.nan, math.inf, -math.inf, 10**400])
def test_distance_parameters_must_be_positive_and_finite(value: float) -> None:
    search = StationIndex.search()
    with pytest.raises(ValueError, match="half_life_km"):
        search.boost_distance(StationIndex.platform, ORIGIN, half_life_km=value)
    with pytest.raises(ValueError, match="weight"):
        search.boost_distance(
            StationIndex.platform, ORIGIN, half_life_km=1, weight=value
        )


@pytest.mark.parametrize(
    "point",
    [
        sift.GeoPoint(90.1, 0),
        sift.GeoPoint(-90.1, 0),
        sift.GeoPoint(0, 180.1),
        sift.GeoPoint(0, -180.1),
        sift.GeoPoint(math.nan, 0),
        sift.GeoPoint(0, math.inf),
        sift.GeoPoint(False, 0),
    ],
)
def test_the_origin_must_have_valid_coordinates(point: sift.GeoPoint) -> None:
    with pytest.raises(ValueError, match="latitude and longitude"):
        StationIndex.search().boost_distance(
            StationIndex.platform, point, half_life_km=1
        )


def test_the_origin_must_be_a_geo_point() -> None:
    point: Any = (52, 4)
    with pytest.raises(TypeError, match="GeoPoint"):
        StationIndex.search().boost_distance(
            StationIndex.platform, point, half_life_km=1
        )


def test_the_geo_point_must_be_filterable() -> None:
    with pytest.raises(FieldError, match="filterable=True"):
        StationIndex.search().boost_distance(
            StationIndex.office, ORIGIN, half_life_km=1
        )


@pytest.mark.parametrize("field", [StationIndex.title, StationIndex.stops])
def test_the_field_must_hold_one_geo_point(field: Any) -> None:
    with pytest.raises(FieldError, match="single geo point"):
        StationIndex.search().boost_distance(field, ORIGIN, half_life_km=1)


@pytest.mark.parametrize("rerank", [False, True])
def test_distance_crosses_the_date_line_and_reads_only_the_chosen_language(
    rerank: bool,
) -> None:
    if rerank:
        backend = backends["default"]
        features = backend.features
        backend.features = replace(
            features,
            supported=features.supported - {Feature.RANKING_BOOST},
            emulated=features.emulated | {Feature.RANKING_BOOST},
        )
    across = sift.GeoPoint(0, -179)
    indexing.update(
        StationIndex,
        [
            {
                "id": number,
                "title": "local train",
                "platform": None,
                "entrance_en": english,
                "entrance_nl": dutch,
                "office": ORIGIN,
            }
            for number, english, dutch in ((1, ORIGIN, across), (2, across, ORIGIN))
        ],
    )
    search = StationIndex.search("train").only(StationIndex.title)
    baseline = search.execute().hits[0].score
    assert baseline is not None
    # Two degrees of longitude at the equator, not 358 degrees.
    ranked = search.boost_distance(
        StationIndex.entrance, ORIGIN, half_life_km=math.radians(2) * 6371, weight=4
    )
    assert not search.spec.boosts
    results = ranked.language("en").execute()
    assert [hit.id for hit in results] == ["1", "2"]
    assert [hit.score for hit in results] == pytest.approx([5 * baseline, 3 * baseline])
    dutch = asyncio.run(ranked.language("nl").aexecute())
    assert [hit.id for hit in dutch] == ["2", "1"]
    assert all(
        hit.doc.entrance is None and hit.doc.title == "local train" for hit in dutch
    )


@pytest.mark.parametrize("engine", [ElasticsearchBackend, OpenSearchBackend])
def test_lucene_decay_skips_documents_without_a_point(
    engine: type[ElasticsearchBackend] | type[OpenSearchBackend],
) -> None:
    ranked = StationIndex.search("train").boost_distance(
        StationIndex.platform, ORIGIN, half_life_km=0.25, weight=1.5
    )
    body = engine("engine", {}).build_body(StationIndex, ranked.spec)
    (query,) = body["query"]["bool"]["must"]
    score = query["function_score"]
    assert score["score_mode"] == "sum" and score["boost_mode"] == "multiply"
    assert score["functions"] == [
        {"weight": 1},
        {
            "filter": {"exists": {"field": "platform"}},
            "exp": {
                "platform": {
                    "origin": {"lat": 0, "lon": 179},
                    "scale": "0.25km",
                    "decay": 0.5,
                }
            },
            "weight": 1.5,
        },
    ]


def test_solr_uses_the_localized_geo_field_for_distance() -> None:
    search = (
        StationIndex.search()
        .language("nl")
        .boost_distance(StationIndex.entrance, ORIGIN, half_life_km=2.5)
    )
    body = SolrBackend("engine", {}).request(StationIndex, search.rewritten())
    assert body["query"]["boost"]["b"] == (
        "sum(1,mul(1.0,pow(0.5,div(geodist(entrance_nl,0.0,179.0),2.5))))"
    )


def test_postgres_binds_the_origin_and_guards_against_underflow() -> None:
    backend = PostgresBackend("engine", {"OPTIONS": {"url": "postgresql+psycopg://"}})
    ranked = StationIndex.search().boost_distance(
        StationIndex.platform, sift.GeoPoint(52.37, 4.89), half_life_km=0.01
    )
    statement, *_ = backend._statements(StationIndex, ranked.spec)
    compiled = statement.compile(dialect=postgresql.psycopg.dialect())
    assert "CASE WHEN" in str(compiled) and "asin" in str(compiled)
    assert {52.37, 4.89, 0.01} <= set(compiled.params.values())
