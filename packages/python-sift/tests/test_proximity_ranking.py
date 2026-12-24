import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.query import rerank
from python_sift.query.ranking import ProximityBoost
from python_sift.testing import PLACES
from python_sift.testing import ConformancePlaceIndex as Place


@pytest.mark.parametrize(
    ("value", "lift"),
    [
        ("blue blue sea", 1),
        ("blue sea", 0),
        ("blue blue bright sea", 0.5),
        ("blue blue bright blue sea", 0.5),
        ("blue blue bright green sea", 1 / 3),
        (["blue", "blue sea"], 0),
        (["blue blue over sea", "BLUE, blue sea"], 1),
        (None, 0),
    ],
)
def test_repeated_words_need_distinct_occurrences_in_one_value(value, lift):
    boost = ProximityBoost("title", 1, ("blue", "blue", "sea"))
    assert boost.factor(value) == lift


def test_proximity_follows_the_query_and_combines_with_pins_and_filters():
    indexing.update(Place, PLACES)
    ranked = Place.search().boost_proximity(Place.body, weight=3)
    assert not ranked.query("sea").rewritten().boosts
    assert not ranked.rewritten().boosts
    plain = next(h for h in Place.search("quiet sea").execute() if h.id == "1")
    assert plain.score is not None
    search = ranked.query("quiet sea").boost_if(Place.kind == "cottage", factor=2)
    # Three words between "quiet" and "sea".
    assert search.execute().hits[0].score == pytest.approx(plain.score * 1.75 * 2)
    pinned = ranked.query(sift.Pinned(("2",), sift.Match("sea view")))
    assert [h.id for h in pinned.execute()][:2] == ["2", "4"]
    assert ranked.query("sea view").rewritten().boosts == (
        ProximityBoost("body", 3, ("sea", "view")),
    )


def test_proximity_requires_searchable_text_and_a_bounded_lift():
    for weight in (0, -1, True, float("nan"), 1001):
        with pytest.raises(ValueError):
            Place.search().boost_proximity(Place.body, weight=weight)
    with pytest.raises(sift.FieldError):
        Place.search().boost_proximity(Place.kind)
    with pytest.raises(sift.UnsupportedFeature, match="boost_proximity"):
        Place.search("quiet sea").boost_proximity(Place.body).snapshot().execute()


@pytest.mark.parametrize(
    ("typed", "title", "expected"),
    [
        ("desk lamp -red", "desk lamp", 1),
        ("desk -red lamp", "desk reading lamp", 0.5),
        ("desk lamp or light", "desk light", 1),
        ('"desk lamp" or light', "light", 0),
        ('"desk lamp" or light', "desk lamp", 1),
        ('desk or "writing table" lamp', "writing table reading lamp", 0.5),
        ("desk desk or lamp", "desk", 0),
        ("desk desk or lamp", "desk lamp", 1),
    ],
)
def test_syntax_rewards_the_closest_complete_alternative(typed, title, expected):
    ranked = Place.search(sift.UserQuery(typed)).boost_proximity(Place.title)
    (boost,) = ranked.rewritten().boosts
    assert isinstance(boost, ProximityBoost)
    assert boost.factor(title) == expected


def test_proximity_uses_the_displayed_fallback_and_canonical_accents():
    class Venue(sift.Index):
        title = sift.TextField(translate=sift.Translate(("en", "nl"), fallback=0.5))
        slug = sift.KeywordField()

        class Meta:
            name = "proximity_venue"

    indexing.update(
        Venue,
        [
            {"id": 1, "slug": "one", "title_en": "café bar", "title_nl": ""},
            {"id": 2, "slug": "two", "title_en": "café bar", "title_nl": "koffie"},
        ],
    )
    search = Venue.search("café bar").language("nl").only(Venue.slug)
    scores = {hit.id: hit.score or 0 for hit in search.execute()}
    ranked = search.boost_proximity(Venue.title)
    assert {hit.id: hit.score for hit in ranked.execute()} == {
        "1": scores["1"] * 2,
        "2": scores["2"],
    }
    (boost,) = ranked.rewritten().boosts
    assert isinstance(boost, ProximityBoost)
    assert boost.factor("cafe\u0301 bar") == 1


def test_facet_lookups_do_not_pay_for_proximity(monkeypatch):
    indexing.update(Place, PLACES)
    monkeypatch.setattr(rerank, "MAX_HITS", 1)
    search = Place.search("sea view").boost_proximity(Place.body)
    assert [(b.value, b.count) for b in search.facet_values(Place.kind, "ap")] == [
        ("apartment", 2)
    ]
