import asyncio
from dataclasses import replace

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.fallback import afirst_match, first_match
from python_sift.query import curation, rewrite
from python_sift.query.curation import Curation
from python_sift.schema import translations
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


def test_estimated_empty_groups_are_checked_with_the_same_restrictions(
    places, monkeypatch
):
    def restrict_groups(index, spec, backend):
        if spec.collapse:
            return replace(spec, filters=(*spec.filters, Place.price < 200))
        return spec

    monkeypatch.setattr(rewrite, "rewriters", [restrict_groups])
    backend = places.get_backend()
    execute = backend._execute
    asked = []

    def estimate(index, spec):
        asked.append(spec.collapse)
        return replace(execute(index, spec), total_is_exact=spec.collapse is None)

    monkeypatch.setattr(backend, "_execute", estimate)
    # The facet excludes the garden and the rewriter excludes the city loft.
    search = (
        places.query("garden")
        .facet(Place.kind.terms().select("apartment"))
        .collapse(Place.kind)
    )
    choices = {"city": sift.Match("city"), "nearby": sift.Match("sea")}
    for chosen in (
        first_match(search, choices),
        asyncio.run(afirst_match(search, choices)),
    ):
        assert chosen.strategy == "nearby"
        assert [hit.id for hit in chosen.results] == ["4"]
        assert chosen.search.spec.collapse == chosen.results.spec.collapse == "kind"
        assert not chosen.results.total_is_exact
    assert asked == ["kind", None, "kind", None, "kind"] * 2


@pytest.mark.parametrize("text", ["forest", "absent"])
def test_an_unconfirmed_group_count_does_not_trigger_fallback(
    places, monkeypatch, text
):
    backend = places.get_backend()
    execute = backend._execute

    def estimate(index, spec):
        found = execute(index, spec)
        if spec.collapse:
            return replace(found, hits=(), total=0, total_is_exact=False)
        return replace(found, total_is_exact=bool(found.hits))

    monkeypatch.setattr(backend, "_execute", estimate)
    search = places.query(text).collapse(Place.kind)
    choices = {"nearby": sift.Match("sea")}
    for chosen in (
        first_match(search, choices),
        asyncio.run(afirst_match(search, choices)),
    ):
        assert chosen.strategy == "original"
        assert chosen.results.spec.collapse == "kind"
        assert not chosen.results.hits


@pytest.mark.parametrize("confirmed", [True, False])
def test_an_empty_collapsed_correction_needs_confirmation_before_the_next_query(
    places, monkeypatch, confirmed
):
    backend = places.get_backend()
    execute = backend._execute

    def estimate(index, spec):
        found = execute(index, spec)
        if spec.collapse or (spec.query == sift.Match("cottage") and not confirmed):
            return replace(found, total_is_exact=False)
        return found

    monkeypatch.setattr(backend, "_execute", estimate)
    search = (
        places.query("cotage").filter(Place.kind == "apartment").collapse(Place.kind)
    )
    choices = {"nearby": sift.Match("sea")}
    for chosen in (
        first_match(search, choices, spelling=True),
        asyncio.run(afirst_match(search, choices, spelling=True)),
    ):
        assert chosen.strategy == ("nearby" if confirmed else "original")


def test_rejects_rechoosing_a_query_mid_search(places):
    for search in (places.page(2), places.snapshot()):
        with pytest.raises(ValueError, match="first page"):
            first_match(search, spelling=True)


def test_a_correction_needs_each_word_in_a_permitted_document(places):
    # "forest" is only in the cabin, which the filter leaves out.
    typed = places.query("cotage forrest")
    choices = {"nearby": sift.Match("sea")}
    cottages = [
        typed.filter(Place.kind == "cottage"),
        typed.facet(Place.kind.terms().select("cottage")),
    ]
    for search in cottages:
        for chosen in (
            first_match(search, choices, spelling=True),
            asyncio.run(afirst_match(search, choices, spelling=True)),
        ):
            assert chosen.strategy == "nearby"
            assert chosen.suggestion is None
    # Without the filter each word has a document, though not on this page.
    chosen = first_match(typed.page(1, size=1), choices, spelling=True)
    assert chosen.strategy == "spelling"
    assert str(chosen.suggestion) == "cottage forest"


def test_a_correction_the_hits_prove_takes_no_extra_search(places, monkeypatch):
    backend = places.get_backend()
    asked = []
    original = backend._execute

    def execute(index, spec):
        asked.append(spec)
        return original(index, spec)

    monkeypatch.setattr(backend, "_execute", execute)
    assert first_match(places.query("cotage"), spelling=True).strategy == "spelling"
    assert len(asked) == 2, "the original and the correction"


def test_documents_a_rule_pins_do_not_make_a_correction_win(places):
    curation.rules.use(lambda index, language: [Curation("cottage", pinned=("3",))])
    try:
        cabins = places.query("cotage").filter(Place.kind == "cabin")
        choices = {"woods": sift.Match("forest")}
        for chosen in (
            first_match(cabins, choices, spelling=True),
            asyncio.run(afirst_match(cabins, choices, spelling=True)),
        ):
            assert chosen.strategy == "woods"
        chosen = first_match(places.query("cotage"), choices, spelling=True)
        assert chosen.strategy == "spelling"
        assert [hit.id for hit in chosen.results] == ["3", "1"]
    finally:
        curation.rules.source = None


def test_the_chosen_search_keeps_the_default_language(places):
    class PostcardIndex(sift.Index):
        title = sift.TextField(
            translate=sift.Translate(languages=("en", "nl"), fallback=0)
        )

        class Meta:
            name = "fallback_postcards"

    cards = [
        {"id": str(n), "title_en": "Lighthouse", "title_nl": "Vuurtoren"}
        for n in range(3)
    ]
    indexing.update(PostcardIndex, cards)
    typed = PostcardIndex.search("lighthuose").page(1, size=2)
    chosen = first_match(typed, spelling=True)
    assert chosen.strategy == "spelling"
    with translations.using("nl"):
        assert len(chosen.search.page(2).execute().hits) == 1
