import asyncio
import pickle
from typing import Any

import pytest

import python_sift as sift
from python_sift import configuration, indexing
from python_sift.backends.base.handler import backends
from python_sift.fallback import afirst_match, first_match
from python_sift.interpret import Bound, QueryFilters
from python_sift.params import Query
from python_sift.query import curation
from python_sift.query.curation import Curation
from python_sift.testing import PLACES
from python_sift.testing import ConformancePlaceIndex as Place

RULES = QueryFilters(
    {
        "apartments": Place.kind == "apartment",
        "garden": Place.amenities == "garden",
        "garden homes": Place.kind == "cottage",
        "under": Bound(Place.price, "lt"),
        "at most": Bound(Place.price, "lte"),
        "since": Bound(Place.listed, "gte"),
    }
)


class Params(sift.SearchParams):
    q = Query(extract=RULES)

    class Meta:
        index = Place


class SyntaxParams(Params):
    q = Query(extract=RULES, syntax=True)


def test_inherited_filter_rules_are_checked_against_the_target_index():
    class Base(sift.SearchParams):
        q = Query(extract=RULES)

    class Other(sift.Index):
        kind = sift.KeywordField()

        class Meta:
            name = "other_places"

    class OtherParams(Base):
        class Meta:
            index = Other

    with pytest.raises(sift.ConfigurationError, match="apartments.*kind.*filterable"):
        OtherParams.validate_extraction()
    with pytest.raises(sift.ConfigurationError, match="under.*price"):
        QueryFilters({"under": Bound(Place.price, "lt")}).validate(Other)


def test_extraction_validation_waits_for_configuration_without_calling_search(
    monkeypatch,
):
    def needs_request():
        pytest.fail("The index's search override needs a request.")

    monkeypatch.setattr(Place, "search", needs_request)

    class SeasonalParams(Params):
        q = Query(extract=QueryFilters({"summer": sift.Q(season="summer")}))

    with pytest.raises(sift.ConfigurationError, match="summer.*season"):
        SeasonalParams.validate_extraction()
    settings = configuration.IndexSettings(
        added=(
            configuration.AddedField(
                "season", "keyword", "extras", "season", filterable=True
            ),
        )
    )
    previous = configuration.provider
    try:
        configuration.use(lambda index: settings if index is Place else None)
        SeasonalParams.validate_extraction()
    finally:
        configuration.use(previous)


@pytest.mark.parametrize("price_field", [sift.FloatField, sift.DecimalField])
def test_bounds_allow_other_numeric_fields_but_keep_dates_distinct(price_field):
    class Other(sift.Index):
        price = price_field(filterable=True)
        listed = sift.DateTimeField(filterable=True)

        class Meta:
            name = "other_prices"

    rules = QueryFilters({"under": Bound(Place.price, "lt")})
    rules.validate(Other)
    assert rules.parse("under 10").apply(Other.search()).spec.filters == (
        Other.price < 10,
    )
    with pytest.raises(sift.ConfigurationError, match="since.*listed.*datetime.*date"):
        QueryFilters({"since": Bound(Place.listed, "gte")}).validate(Other)


def ids(search) -> list[str]:
    return [hit.id for hit in search.execute()]


def suggested(results, **options) -> str | None:
    """The suggestion, checked to be the same sync and async."""
    found = results.suggest(**options)
    assert asyncio.run(results.asuggest(**options)) == found
    return str(found) if found is not None else None


@pytest.fixture(params=["memory", "sqlite"])
def places(request, search_backends, tmp_path):
    if request.param == "sqlite":
        search_backends["default"] = {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": f"sqlite:///{tmp_path / 'places.db'}"},
        }
    indexing.update(Place, PLACES)
    return Place.search()


def test_filters_use_the_longest_phrase_and_keep_existing_restrictions(places):
    parsed = RULES.parse("Garden  Homes quiet AT MOST 120")
    assert parsed.text == "quiet"
    assert [m.phrase for m in parsed.matches] == ["Garden  Homes", "AT MOST 120"]
    assert [hit.id for hit in parsed.apply(places).execute()] == ["1"]
    limited = parsed.apply(places.filter(Place.price < 120))
    assert not asyncio.run(limited.aexecute()).total


def test_filters_alone_and_typed_bounds(places):
    parsed = RULES.parse("apartments under 200 since 2026-03-01")
    assert parsed.text == ""
    assert [hit.id for hit in parsed.apply(places).execute()] == ["4"]


def test_query_parameter_preserves_input_and_search_syntax(places):
    raw = 'apartments "sea view"'
    params = SyntaxParams.parse({"q": raw})
    assert params.values["q"] == raw
    result = params.search().execute()
    assert [hit.id for hit in result] == ["4"]
    assert result.query_text == '"sea view"'
    assert Params.parse({"q": "garden homes"}).search().execute().total == 1


@pytest.mark.parametrize(
    "text",
    [
        '"garden homes"',
        "-apartments",
        "gardeners",
        "garden or apartments",
        "under 1.5",
        "under",
        "under 123456789012345678901",
        "since 2026-02-31",
    ],
)
def test_ambiguous_or_invalid_phrases_stay_text(text):
    parsed = RULES.parse(text)
    assert not parsed.matches and parsed.text == text


def test_duplicate_phrases_and_unfilterable_fields_are_refused():
    with pytest.raises(sift.ConfigurationError, match="Duplicate"):
        QueryFilters({"RED": Place.price < 10, "red ": Place.price > 20})
    with pytest.raises(sift.ConfigurationError, match="filterable"):
        Bound(Place.title, "lt")


@pytest.mark.parametrize("definition", [Params, SyntaxParams])
@pytest.mark.parametrize(
    ("typed", "corrected", "hits"),
    [
        ("Garden  Homes  quiat AT MOST 120", "Garden  Homes  quiet AT MOST 120", ["1"]),
        ("lfot under 300", "loft under 300", ["2"]),
        ("since 2026-02-15 cabni", "since 2026-02-15 cabin", ["3"]),
        ("quiat", "quiet", ["1"]),
    ],
)
def test_a_suggestion_corrects_the_input_and_keeps_its_filters(
    places, definition, typed, corrected, hits
):
    search = definition.parse({"q": typed}).search()
    results = search.execute()
    assert not results.total
    assert suggested(results) == suggested(results, verify=False) == corrected
    params = definition.parse({"q": typed})
    assert params.to_json(results, fields=[])["suggestion"] == corrected
    for fallback in (
        first_match(search, spelling=True),
        asyncio.run(afirst_match(search, spelling=True)),
    ):
        assert str(fallback.suggestion) == corrected
        assert [hit.id for hit in fallback.results] == hits
    followed = definition.parse({"q": corrected}).search()
    assert followed.spec.filters == search.spec.filters
    assert ids(followed) == hits


def test_a_suggestion_leaves_words_inside_filter_phrases_alone(places):
    rules = QueryFilters({"lfot": Place.kind == "apartment"})
    results = rules.parse('LFOT "lfot"').apply(places).execute()
    assert suggested(results) == 'LFOT "loft"'


@pytest.mark.parametrize(
    ("typed", "corrected"),
    [("cabni garedn", "cabin garden"), ("garedn under 130", "garden under 130")],
)
def test_a_correction_cannot_turn_text_into_a_filter(places, typed, corrected):
    search = Params.parse({"q": typed}).search()
    results = search.execute()
    assert not results.hits
    assert results.query_text
    correction = search.suggest(results.query_text)
    assert correction is not None
    literal = search.query(correction.text)
    followed = Params.parse({"q": corrected}).search()
    assert ids(literal) and ids(followed)
    assert literal.spec.filters != followed.spec.filters
    assert suggested(results) is None
    assert suggested(results, verify=False) is None
    choices = {"nearby": sift.Match("sea")}
    for fallback in (
        first_match(search, choices, spelling=True),
        asyncio.run(afirst_match(search, choices, spelling=True)),
    ):
        assert fallback.strategy == "nearby"
        assert fallback.suggestion is None


def test_a_correction_that_completes_a_phrase_leaves_the_last_word_whole(places):
    rules = QueryFilters({"garden": Place.amenities == "garden"})

    class Typing(Params):
        q = Query(extract=rules)

    # "cott" would only find the cottage as a word still being typed.
    results = Typing.parse({"q": "cott garedn"}).search().execute()
    assert suggested(results) is None
    assert not Typing.parse({"q": "cott garden"}).search().execute().total


def test_a_pin_alone_doesnt_prove_a_completed_phrase(places):
    rules = QueryFilters({"garden": Place.kind == "apartment"})
    curation.rules.use(lambda index, language: [Curation("quiet", pinned=("2",))])
    try:
        assert ids(rules.parse("quiet garden").apply(places)) == ["2"]
        results = rules.parse("quiat garedn").apply(places).execute()
        assert suggested(results) is None
    finally:
        curation.rules.source = None


def test_a_correction_that_would_drop_a_filter_isnt_suggested(places):
    rules = QueryFilters(
        {
            "homes": Place.kind == "cottage",
            "garden homes": Place.amenities == "garden",
        }
    )
    search = rules.parse("garedn homes").apply(places)
    results = search.execute()
    assert suggested(results) is None
    assert suggested(results, verify=False) is None
    assert first_match(search, spelling=True).strategy == "original"
    assert asyncio.run(afirst_match(search, spelling=True)).strategy == "original"


def test_a_replaced_query_is_corrected_on_its_own(places):
    search = Params.parse({"q": "quiat under 200"}).search()
    assert suggested(search.query("lfot").execute()) is None
    assert suggested(search.query("cottgae").execute()) == "cottage"
    assert suggested(search.page(1, size=5).execute()) == "quiet under 200"

    class Plain(sift.SearchParams):
        text = Query()

        class Meta:
            index = Place

    again = Plain.parse({"text": "quiat"}).search(search)
    assert suggested(again.execute()) == "quiet"


def test_the_typed_input_stays_out_of_equality_caches_and_pickles(search_backends):
    class Store:
        def __init__(self) -> None:
            self.kept: dict[str, bytes] = {}

        def get(self, key: str) -> Any:
            return pickle.loads(self.kept[key]) if key in self.kept else None

        def set(self, key: str, value: Any, timeout: float | None) -> None:
            self.kept[key] = pickle.dumps(value)

        async def aget(self, key: str) -> Any:
            return self.get(key)

        async def aset(self, key: str, value: Any, timeout: float | None) -> None:
            self.set(key, value, timeout)

    indexing.update(Place, PLACES)
    store = Store()
    backends["default"].cache = sift.ResultCache(store)
    first = Params.parse({"q": "under 200 quiat"}).search()
    second = Params.parse({"q": "UNDER  200 quiat"}).search()
    assert first == second and hash(first) == hash(second)
    assert "_interpretation" not in repr(first)
    assert pickle.loads(pickle.dumps(first)) == first
    assert pickle.loads(pickle.dumps(first))._interpretation is None

    assert str(first.execute().suggest()) == "under 200 quiet"
    results = second.execute()
    assert results.from_cache
    assert str(results.suggest()) == "UNDER  200 quiet"
    assert store.kept
    assert not any(b"python_sift.interpret" in kept for kept in store.kept.values())


@pytest.mark.parametrize("definition", [Params, SyntaxParams])
@pytest.mark.parametrize("left", [",", "- &", '""', "…"])
def test_leftover_punctuation_isnt_searched_for(places, definition, left):
    parsed = RULES.parse(f"apartments {left} under 200")
    assert parsed.text == ""
    assert ids(parsed.apply(places)) == ["4"]
    search = definition.parse({"q": f"apartments {left} under 200"}).search()
    assert search.spec.query is None
    assert ids(search) == ["4"]


def test_punctuation_without_a_filter_stays_text():
    assert RULES.parse(" , ").text == " , "


@pytest.mark.parametrize("definition", [Params, SyntaxParams])
@pytest.mark.parametrize(
    ("typed", "hits"),
    [
        ("under 200 cott", ["1"]),
        ("cott under 200", []),
        ("cott garden ,", []),
        ("cottage under 200", ["1"]),
        ("under 200 cott garden homes", []),
        ("garden homes cott", ["1"]),
    ],
)
def test_the_word_before_a_final_phrase_is_complete(places, definition, typed, hits):
    assert ids(definition.parse({"q": typed}).search()) == hits


@pytest.mark.parametrize(
    "rule",
    [
        sift.Match("garden"),
        sift.UserQuery("garden"),
        (Place.kind == "cabin") & ~sift.Phrase("sea view"),
        Place.embedding.nearest((1.0, 0.0, 0.0)),
        sift.Pinned(("1",), sift.Match("garden")),
    ],
)
def test_text_and_vector_rules_are_refused(rule):
    with pytest.raises(sift.ConfigurationError, match="text or vector"):
        QueryFilters({"garden": rule})
