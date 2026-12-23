import asyncio

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.fallback import afirst_match, first_match
from python_sift.testing import PLACES
from python_sift.testing import ConformancePlaceIndex as Place


@pytest.fixture(params=["memory", "sqlite"])
def places(request, search_backends, tmp_path):
    if request.param == "sqlite":
        search_backends["default"] = {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": f"sqlite:///{tmp_path / 'places.db'}"},
        }
    indexing.update(Place, PLACES)
    return Place.search()


def test_spelling_precedes_broader_matches(places):
    original = places.query("cotage", fields=[Place.title])
    alternatives = {"broader": sift.Match("sea")}
    for chosen in (
        first_match(original, alternatives, spelling=True),
        asyncio.run(afirst_match(original, alternatives, spelling=True)),
    ):
        assert chosen.strategy == "spelling"
        assert str(chosen.suggestion) == "cottage"
        assert chosen.results.query_text == "cottage"
        assert [hit.id for hit in chosen.results] == ["1"]


def test_fallback_keeps_filters_selections_and_order_for_more_pages(places):
    search = (
        places.query("cotage")
        .filter(Place.price >= 100)
        .facet(Place.kind.terms().select("apartment"))
        .order_by(Place.price.asc())
        .page(1, size=1)
    )
    choices = {
        "garden": sift.Match("garden"),
        "nearby": sift.Match("sea"),
        "city": sift.Match("city"),
    }
    for chosen in (
        first_match(search, choices, spelling=True),
        asyncio.run(afirst_match(search, choices, spelling=True)),
    ):
        assert chosen.strategy == "nearby"
        assert chosen.suggestion is None
        assert [hit.id for hit in chosen.results] == ["4"]
        assert [hit.id for hit in chosen.search.page(2).execute()] == ["2"]


def test_original_wins_on_a_match_or_when_everything_misses(places):
    for text in ("forest", "absent"):
        chosen = first_match(places.query(text), {"other": sift.Match("missing")})
        assert chosen.strategy == "original"
        assert chosen.results.query_text == text


def test_rejects_rechoosing_a_query_mid_search(places):
    for search in (places.page(2), places.snapshot()):
        with pytest.raises(ValueError, match="first page"):
            first_match(search, spelling=True)
