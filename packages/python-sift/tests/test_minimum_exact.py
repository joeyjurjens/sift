"""Searches sift combines itself: every match counts, or the search is refused.

A memory backend without the features stands in for the hosted engines, and
is compared with one that has them.
"""

import asyncio
import datetime as dt
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import minimum
from python_sift.query.nodes import DocumentIds, Hybrid, Match, Pinned, ValueMatch
from python_sift.query.search import Search, SearchSpec
from python_sift.results import Results
from python_sift.testing.documents import PRODUCTS, ConformanceProductIndex

NATIVE = "secondary"
_COMBINED = {
    Feature.TEXT_MINIMUM_MATCH,
    Feature.TEXT_KEYWORD_VALUES,
    Feature.RANKING_PINNED,
}


class PlantIndex(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True, sortable=True)
    family = sift.KeywordField(filterable=True, facetable=True)
    height = sift.IntegerField(
        filterable=True, facetable=True, sortable=True, null=True
    )
    planted = sift.DateField(filterable=True, sortable=True, facetable=True)
    looks = sift.VectorField(dims=2)

    class Meta:
        name = "plants"


def plant(number: int) -> dict[str, Any]:
    words = ["plant"]
    words += ["green"] if number % 2 else ["white"]
    words += ["climbing"] if number % 10 == 0 else []
    words += ["rose"] if number % 15 == 0 else []
    return {
        "id": f"{number:02}",
        "title": " ".join(words),
        "code": f"gr{number:02}",
        "family": ("fern", "moss", "palm")[number % 3],
        "height": None if number % 7 == 0 else 100 - number,
        "planted": dt.date(2026, 1 + number % 4, 1),
        "looks": (1.0, number / 10),
    }


COUNT = 60


@pytest.fixture(autouse=True)
def plants(monkeypatch) -> None:
    monkeypatch.setattr(minimum, "BATCH", 8)
    monkeypatch.setattr(minimum, "MAX_IDS", 10)
    indexing.update(PlantIndex, map(plant, range(COUNT)), using=("default", NATIVE))


def hosted(limits: Limits = Limits()) -> Any:
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - _COMBINED,
        emulated=backend.features.emulated | _COMBINED,
        limits=limits,
    )
    return backend


@pytest.fixture
def requests(monkeypatch) -> list[SearchSpec]:
    """The searches the engine gets."""
    backend = hosted()
    sent: list[SearchSpec] = []
    execute = backend._execute

    def recorded(index: Any, spec: SearchSpec) -> Results[Any]:
        sent.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    return sent


def most_ids(requests: list[SearchSpec]) -> int:
    return max(
        (
            len(node.ids)
            for spec in requests
            for node in spec.filters
            if isinstance(node, DocumentIds)
        ),
        default=0,
    )


def ids(results: Results[Any]) -> list[str]:
    return [hit.id for hit in results]


def words(text: str, at_least: float, **options: Any) -> Search[PlantIndex]:
    fields = (PlantIndex.title.boosted(1),)
    return PlantIndex.search().query(Match(text, fields, at_least=at_least, **options))


def assert_like_native(search: Search[PlantIndex]) -> Results[PlantIndex]:
    """The same documents and counts, on one page, sync and async."""
    whole = search.page(1, size=100)
    ours, native = whole.execute(), whole.using(NATIVE).execute()
    assert sorted(ids(ours)) == sorted(ids(native))
    assert ours.total == native.total == len(ours)
    assert ours.total_is_exact
    assert dict(ours.facets) == dict(native.facets)
    again = asyncio.run(whole.aexecute())
    assert ids(again) == ids(ours)
    assert again.facets == ours.facets
    return ours


def refused(search: Search[PlantIndex], match: str) -> None:
    with pytest.raises(UnsupportedFeature, match=match):
        search.execute()
    with pytest.raises(UnsupportedFeature, match=match):
        asyncio.run(search.aexecute())


@pytest.mark.usefixtures("requests")
@pytest.mark.parametrize("size", [1, 7, 25, 100])
def test_pages_hold_every_match_once(size):
    search = words("plant green rose", 2)
    expected = assert_like_native(search)
    walked = []
    for number in range(1, expected.total // size + 2):
        page = search.page(number, size=size).execute()
        assert page.total == expected.total
        walked += ids(page)
    assert walked == ids(expected)


@pytest.mark.parametrize("most", [61, 62, 63, 64, 100])
def test_batches_stay_within_the_engines_own_limit(most):
    hosted(Limits(max_total_hits=most, max_page_size=9))
    search = words("plant absent", 1)
    pages = [search.page(number, size=6).execute() for number in range(1, 11)]
    assert {page.total for page in pages} == {COUNT}
    assert len({key for page in pages for key in ids(page)}) == COUNT


def test_a_word_with_too_many_matches_is_looked_up_among_the_others(
    monkeypatch, requests
):
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    found = assert_like_native(words("plant climbing rose", 2))
    assert ids(found)[0] == "00", "the only match on all three words, with 30"
    assert {hit.id for hit in found} == {"00", "10", "15", "20", "30", "40", "45", "50"}
    assert 0 < most_ids(requests) <= minimum.MAX_IDS
    # A prefix too common to fetch, narrowed by a rarer word.
    typed = assert_like_native(words("climbing pl", 2, prefix_last=True))
    assert typed.total == 6
    # Relaxing recounts with the same word searches.
    relaxed = words("plant climbing rose fern bark", -1, relax=True)
    assert ids(relaxed.page(1, size=100).execute()) == ["00", "30"]


def test_the_order_does_not_depend_on_how_many_ids_go_together(monkeypatch):
    hosted()
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    searches = [
        words("plant climbing rose", 2),
        words("climbing pl", 2, prefix_last=True),
        words("plant climbing rose", 2).facet(PlantIndex.family.terms()),
    ]
    for search in searches:
        orders = []
        for most in (2, 4, 5, 10, 1000):
            monkeypatch.setattr(minimum, "MAX_IDS", most)
            found = search.page(1, size=100).execute()
            orders.append([(hit.id, hit.score) for hit in found])
        assert all(order == orders[0] for order in orders)
        assert len(orders[0]) > 5


def test_a_word_looked_up_among_the_others_forgives_no_extra_typos(monkeypatch):
    """Typesense reads a word as a typo when no filtered document has it."""
    backend = hosted()
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    monkeypatch.setattr(minimum, "MAX_IDS", 4)
    execute = backend._execute

    def forgiving(index: Any, spec: SearchSpec) -> Results[Any]:
        found = execute(index, spec)
        return found if found.total else execute(index, replace(spec, query=None))

    monkeypatch.setattr(backend, "_execute", forgiving)
    found = words("green climbing rose", 2).execute()
    assert sorted(ids(found)) == ["00", "15", "30", "45"]


def test_too_many_matches_on_words_that_are_enough_are_refused(monkeypatch, requests):
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    refused(words("rose plant", 1), "over 20 matches.*filters")
    requests.clear()
    # Two common words are enough for a result that has no other word.
    refused(words("plant green rose", 2), "over 20 matches")
    assert all(spec.page == 1 for spec in requests)
    narrowed = words("rose plant", 1).filter(PlantIndex.family == "moss")
    assert assert_like_native(narrowed).total == 20


def test_the_engines_limit_is_named_when_it_is_the_reason():
    hosted(Limits(max_total_hits=30))
    refused(words("plant", 1), r"max_total_hits \(30\)")


def test_an_estimated_total_is_refused(monkeypatch):
    backend = hosted()
    execute = backend._execute
    monkeypatch.setattr(
        backend,
        "_execute",
        lambda index, spec: replace(execute(index, spec), total_is_exact=False),
    )
    refused(words("rose", 1), "inexact total")
    refused(PlantIndex.search("gr05"), "inexact total")


@pytest.mark.parametrize("writes", [1, 100])
def test_a_write_between_batches_never_drops_or_repeats_a_hit(monkeypatch, writes):
    backend = hosted()
    execute = backend._execute
    left = [f"{number:02}" for number in range(min(writes, COUNT))]

    def written_to(index: Any, spec: SearchSpec) -> Results[Any]:
        found = execute(index, spec)
        if spec.page == 1 and left:
            backend.delete(index, [left.pop(0)]).wait()
        return found

    monkeypatch.setattr(backend, "_execute", written_to)
    search = words("plant", 1).page(1, size=100)
    if writes == 1:
        found = search.execute()
        assert found.total == len(set(ids(found))) == COUNT - 1
    else:
        with pytest.raises(UnsupportedFeature, match="while the matches change"):
            search.execute()


@pytest.mark.usefixtures("requests")
def test_codes_and_words_are_combined_completely():
    assert ids(assert_like_native(PlantIndex.search("gr42"))) == ["42"]
    boosted = [PlantIndex.title.boosted(1), PlantIndex.code.boosted(1)]
    typed = PlantIndex.search().query(sift.Autocomplete("gr", tuple(boosted)))
    # Green plants by a word, and all of them by their code.
    assert assert_like_native(typed).total == COUNT


@pytest.fixture
def products(monkeypatch) -> Search[ConformanceProductIndex]:
    backend = hosted()
    indexing.update(ConformanceProductIndex, PRODUCTS)
    execute = backend._execute

    def projected(index: Any, spec: SearchSpec) -> Results[Any]:
        # Hosted engines send back only the requested attributes as JSON.
        found = execute(index, spec)
        if spec.fields is not None:
            for hit in found:
                data = index.to_json(hit.doc._data)
                hit.doc._data = index.from_json(
                    {name: data[name] for name in spec.fields}
                )
        return found

    monkeypatch.setattr(backend, "_execute", projected)
    return ConformanceProductIndex.search()


def test_nested_keywords_match_without_returning_the_elements(products):
    index = ConformanceProductIndex
    red = products.query(ValueMatch(index.variants.color.name, "red"))
    assert sorted(ids(red.only(index.title).execute())) == ["1", "2"]
    values = red.facet_values(index.author.country, "n")
    assert [(b.value, b.count) for b in values] == [("nl", 1)]


def test_nested_summaries_sort_across_batches_without_returning_the_elements(
    products, monkeypatch
):
    monkeypatch.setattr(minimum, "MAX_IDS", 1)
    index = ConformanceProductIndex
    matching = products.query(Match("runner", at_least=1)).only(index.title)
    ordered = matching.order_by(index.variants.stock.max().desc())
    assert ids(ordered.execute()) == ["2", "1"]


FACETS: list[Callable[[], tuple[Any, ...]]] = [
    lambda: (PlantIndex.family.terms(size=2),),
    lambda: (PlantIndex.family.terms(size=1).select("fern"), PlantIndex.height.stats()),
    lambda: (
        PlantIndex.family.terms(multi=True).select("fern", "moss"),
        PlantIndex.height.ranges([(None, 50), (50, 80), (80, None)], stats=True),
    ),
    lambda: (
        PlantIndex.family.terms(),
        PlantIndex.height.ranges([(None, 70), (70, None)], multi=True).select(
            (None, 70)
        ),
    ),
    lambda: (
        PlantIndex.height.histogram(interval=25),
        PlantIndex.planted.histogram(interval=sift.CalendarInterval.MONTH),
    ),
]


@pytest.mark.parametrize("facets", FACETS)
@pytest.mark.parametrize("text", ["plant absent", "climbing rose"])
def test_facets_count_every_match_a_few_ids_at_a_time(requests, facets, text):
    assert_like_native(words(text, 1).facet(*facets()))
    assert 0 < most_ids(requests) <= minimum.MAX_IDS


@pytest.mark.parametrize("writes", [1, 100])
@pytest.mark.parametrize("most", [10, 1000])
def test_facets_count_the_same_matches_as_the_total(monkeypatch, writes, most):
    """A write after the words were searched has it start over once."""
    backend = hosted()
    monkeypatch.setattr(minimum, "MAX_IDS", most)
    execute = backend._execute
    left = [f"{number:02}" for number in range(min(writes, COUNT))]

    def written_to(index: Any, spec: SearchSpec) -> Results[Any]:
        if spec.facets and left:
            backend.delete(index, [left.pop(0)]).wait()
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", written_to)
    search = words("plant", 1).facet(PlantIndex.family.terms())
    if writes == 1:
        found = search.execute()
        buckets = found.facets[PlantIndex.family].buckets
        assert found.total == sum(b.count for b in buckets) == COUNT - 1
    else:
        refused(search, "while the matches change")


def test_capped_batches_are_counted_from_all_matching_documents(monkeypatch):
    hosted()
    monkeypatch.setattr(minimum, "FACET_SCAN", 1)
    by_family = PlantIndex.family.terms()
    search = words("plant", 1).only(PlantIndex.title)
    assert_like_native(search.facet(by_family))
    chosen = PlantIndex.family.terms(multi=True, size=1).select("palm", "absent")
    assert_like_native(search.facet(chosen))
    assert_like_native(
        search.facet(chosen, PlantIndex.height.terms().select(95, 96, 97))
    )
    # Few enough ids for one filter leave the counting to the engine.
    assert_like_native(words("climbing", 1).facet(by_family))


def test_numbers_and_dates_sort_every_match(requests):
    search = words("plant absent", 1).page(1, size=100)
    for order in (
        [PlantIndex.height.asc()],
        [PlantIndex.height.desc()],
        [PlantIndex.planted.desc(), PlantIndex.height.asc()],
    ):
        ordered = search.order_by(*order)
        assert ids(ordered.execute()) == ids(ordered.using(NATIVE).execute())
        assert ids(ordered.only(PlantIndex.title).execute()) == ids(ordered.execute())
    fern = PlantIndex.family.terms().select("fern")
    picked = search.facet(fern).order_by(PlantIndex.height.asc())
    assert ids(picked.execute()) == ids(picked.using(NATIVE).execute())
    assert most_ids(requests) <= minimum.MAX_IDS


def test_text_sorts_as_many_matches_as_one_filter_holds():
    hosted()
    by_code = PlantIndex.code.desc()
    refused(words("plant", 1).order_by(by_code), "sorting over 10")
    few = words("climbing", 1).order_by(by_code)
    assert ids(few.execute()) == ids(few.using(NATIVE).execute())


def test_pins_only_look_up_themselves(requests):
    match = Match("plant", (PlantIndex.title.boosted(1),), at_least=1)
    pinned = PlantIndex.search().query(Pinned(("41", "gone", "07"), match))
    found = assert_like_native(pinned)
    assert ids(found)[:2] == ["41", "07"]
    assert most_ids(requests) == 1, "only the one that no word found"
    filtered = pinned.filter(PlantIndex.family == "palm")
    assert ids(assert_like_native(filtered))[0] == "41"


@pytest.mark.parametrize("most", [10, 1000])
def test_pins_without_a_score_of_their_own_sort_by_score(monkeypatch, most):
    hosted()
    monkeypatch.setattr(minimum, "MAX_IDS", most)
    match = Match("climbing rose", (PlantIndex.title.boosted(1),), at_least=1)
    pinned = PlantIndex.search().query(Pinned(("41", "07"), match)).page(1, size=100)
    for order in (
        [sift.score.desc()],
        [sift.score.asc()],
        [PlantIndex.planted.asc(), sift.score.desc()],
    ):
        found = pinned.order_by(*order).execute()
        assert ids(found)[:2] == ["41", "07"]
        assert [hit.score for hit in found][:2] == [None, None]
        assert found.total == 10


def test_facet_values_count_every_match_beyond_one_id_filter(requests):
    family = PlantIndex.family
    few = words("climbing", 1)
    native = few.using(NATIVE).facet_values(family, "f")
    assert few.facet_values(family, "f") == native
    assert asyncio.run(few.afacet_values(family, "f")) == native
    many = words("plant", 1).only(PlantIndex.title).page(2, size=1)
    expected = many.using(NATIVE).facet_values(family, "f")
    assert [(b.value, b.count) for b in expected] == [("fern", 20)]
    assert many.facet_values(family, "f") == expected
    assert asyncio.run(many.afacet_values(family, "f")) == expected
    assert most_ids(requests) <= minimum.MAX_IDS


def test_facet_values_refuse_a_partial_union(monkeypatch):
    hosted()
    monkeypatch.setattr(minimum, "MAX_HITS", 40)
    with pytest.raises(UnsupportedFeature, match="facet values over 40 combined"):
        words("green white", 1).facet_values(PlantIndex.family, "f")


@pytest.mark.usefixtures("requests")
@pytest.mark.parametrize("required", [None, 1])
def test_facet_values_of_a_hybrid_search_count_its_text_side(required):
    text = Match("climbing", (PlantIndex.title.boosted(1),), at_least=required)
    fused = PlantIndex.search().query(
        Hybrid(text, PlantIndex.looks.nearest((1, 0), k=5))
    )
    counted = fused.facet(PlantIndex.family.terms()).execute()
    buckets = {b.value: b.count for b in counted.facets[PlantIndex.family].buckets}
    found = fused.facet_values(PlantIndex.family, "f")
    assert [(b.value, b.count) for b in found] == [("fern", buckets["fern"])]
