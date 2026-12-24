"""Searches sift combines itself: every match counts, or the search is refused.

A memory backend without the features stands in for the hosted engines, and
is compared with one that has them.
"""

import asyncio
import datetime as dt
import random
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import composed, minimum, rewrite, stopwords, synonyms
from python_sift.query.nodes import (
    And,
    Autocomplete,
    DocumentIds,
    Everything,
    Fuzzy,
    Hybrid,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    Pinned,
    UserQuery,
    ValueMatch,
)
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


@pytest.mark.parametrize("size", [2, 5, 10, 59, 60])
def test_text_sort_uses_engine_order_across_id_batches(requests, monkeypatch, size):
    monkeypatch.setattr(minimum, "MAX_IDS", size)
    by_code = PlantIndex.code.desc()
    search = words("plant", 1).order_by(by_code).only(PlantIndex.title)
    expected = ids(search.using(NATIVE).page(1, size=100).execute())
    assert ids(search.page(1, size=100).execute()) == expected
    assert ids(search.page(3, size=11).execute()) == expected[22:33]
    chosen = search.facet(PlantIndex.family.terms(multi=True).select("fern"))
    assert ids(chosen.execute()) == ids(chosen.using(NATIVE).execute())
    assert most_ids(requests) <= size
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


TITLE = (PlantIndex.title.boosted(1),)


def text(words: str, **options: Any) -> Match:
    return Match(words, TITLE, **options)


def phrase(words: str) -> Phrase:
    return Phrase(words, TITLE)


def plants_for(query: Node) -> Search[PlantIndex]:
    return PlantIndex.search().query(query)


@pytest.fixture(params=["meilisearch", "typesense"])
def one_query(request, monkeypatch, requests) -> list[SearchSpec]:
    """The searches of an engine that takes one query string: combined
    queries, and any of several words, would be read as something else."""
    backend = backends["default"]
    monkeypatch.setattr(backend, "family", request.param)
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {Feature.RANKING_BOOST},
        emulated=backend.features.emulated | {Feature.RANKING_BOOST},
    )
    execute = backend._execute

    def strict(index: Any, spec: SearchSpec) -> Results[Any]:
        for node in spec.query.walk() if spec.query else ():
            assert not isinstance(node, And | Or | Not), node
            if isinstance(node, Match) and node.operator is Operator.OR:
                assert len(node.text.split()) < 2, node
        if request.param == "meilisearch" and spec.query == text(
            "clmbing", operator=Operator.AND
        ):
            # It forgives typos in every query.
            spec = replace(spec, query=Fuzzy("clmbing", TITLE))
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", strict)
    return requests


def trees(seed: int) -> Iterator[Node]:
    pick = random.Random(seed)
    words = ("plant", "green", "white", "climbing", "rose", "absent")

    def leaf() -> Node:
        several = " ".join(pick.sample(words, pick.randint(1, 3)))
        return pick.choice(
            [
                text(several),
                text(several, operator=Operator.AND),
                text(several, at_least=2),
                text("plant gre", prefix_last=True),
                phrase("green climbing"),
                Fuzzy("clmbing rose", TITLE),
                Autocomplete("plant cl", TITLE),
                UserQuery("green or rose -climbing", TITLE),
                ValueMatch("code", f"gr{pick.randrange(COUNT):02}"),
                ValueMatch("code", "gr1", prefix=True),
                Everything(),
            ]
        )

    def tree(depth: int) -> Node:
        kind = pick.choice((And, Or, Not, None)) if depth else None
        if kind is None:
            return leaf()
        if kind is Not:
            return Not(tree(depth - 1))
        return kind(tuple(tree(depth - 1) for _ in range(pick.randint(2, 3))))

    while True:
        node = tree(3)
        if isinstance(node, And | Or | Not):
            yield node


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("most", [None, 25])
def test_combined_queries_find_what_an_engine_that_combines_them_does(
    one_query, monkeypatch, seed, most
):
    if most is not None:
        monkeypatch.setattr(minimum, "MAX_HITS", most)
    answered = 0
    source = trees(seed)
    for _ in range(40):
        search = plants_for(next(source)).page(1, size=100)
        native = search.using(NATIVE).execute()
        try:
            ours = search.execute()
        except UnsupportedFeature:
            assert most is not None
            continue
        answered += 1
        assert sorted(ids(ours)) == sorted(ids(native)), search.spec.query
        assert ours.total == native.total and ours.total_is_exact
    assert answered == 40 if most is None else answered >= 8
    assert most_ids(one_query) <= minimum.MAX_IDS


@pytest.mark.usefixtures("one_query")
def test_combined_queries_page_count_sort_and_pin_like_any_other():
    mixed = (text("climbing rose") | phrase("green rose")) & ~text("white")
    search = plants_for(mixed | text("rose white", operator=Operator.AND))
    whole = assert_like_native(search)
    walked = [
        key
        for number in range(1, whole.total + 1)
        for key in ids(search.page(number, size=1).execute())
    ]
    assert walked == ids(whole)
    for facets in FACETS:
        assert_like_native(search.facet(*facets()))
    ordered = search.order_by(PlantIndex.height.asc())
    assert ids(ordered.execute()) == ids(ordered.using(NATIVE).execute())
    assert ids(search.collapse(PlantIndex.family).execute())[0] == ids(whole)[0]
    values = search.facet_values(PlantIndex.family, "f")
    assert values == search.using(NATIVE).facet_values(PlantIndex.family, "f")
    pinned = plants_for(Pinned(("41", "gone"), mixed))
    assert ids(assert_like_native(pinned))[0] == "41"
    lifted = search.boost_if(PlantIndex.height == 55, factor=100).execute()
    assert ids(lifted)[0] == "45"
    assert [hit.id for hit in search.snapshot().scan(size=3)] == walked
    first = search.page(1, size=2).execute()
    after = search.page(1, size=2).after(first.next_cursor).execute()
    assert ids(first) + ids(after) == walked[:4]


@pytest.mark.usefixtures("one_query")
def test_combined_scores_add_up_and_leaving_out_adds_nothing():
    def scores(query: Node) -> dict[str, float | None]:
        found = plants_for(query).page(1, size=100).execute()
        return {hit.id: hit.score for hit in found}

    # Beside a word nothing has, the score of "rose" as sift counts it.
    rose = scores(text("rose") | text("absent"))
    climbing = scores(text("climbing"))
    both = scores(text("rose") & text("climbing"))
    assert both.keys() == rose.keys() & climbing.keys() != set()
    assert scores(text("rose") & ~text("green")).keys() < rose.keys()
    either = plants_for(text("rose") | text("climbing")).execute()
    assert {hit.id for hit in either.hits[:2]} == both.keys(), "on both first"
    assert scores(text("rose") & ~text("absent") & Everything()) == rose
    for unscored in (
        ~text("plant") | ~text("absent"),
        ~text("rose"),
        ~text("rose") & Everything(),
        (~text("rose") & ~text("climbing")) | ~text("green"),
    ):
        assert set(scores(unscored).values()) == {1.0}


@pytest.mark.usefixtures("one_query")
@pytest.mark.parametrize(
    "beside",
    [
        ~text("rose"),
        ~text("rose") | ~text("absent"),
        ~text("rose") & ~text("absent"),
        ~text("rose") & Everything(),
    ],
)
def test_lacking_a_word_never_ranks_above_having_another(beside):
    climbing = {f"{number:02}" for number in range(0, COUNT, 10)}
    search = plants_for(text("climbing") | beside)
    found = search.page(1, size=100).execute()
    assert set(ids(found)[: len(climbing)]) == climbing
    assert {hit.score for hit in found.hits[len(climbing) :]} == {0.0}
    assert all(hit.score for hit in found.hits[: len(climbing)])


@pytest.mark.usefixtures("one_query")
@pytest.mark.parametrize("field", [PlantIndex.title, PlantIndex.code])
def test_a_probe_cut_short_to_leave_out_is_completed_for_results(field):
    rose = text("rose")
    codes = Autocomplete("gr", (PlantIndex.code.boosted(1),))
    words = text("plant")
    for common in (codes, words):
        for query in ((rose & ~common) | common, common | (rose & ~common)):
            assert assert_like_native(plants_for(query).only(field)).total == COUNT


@pytest.mark.usefixtures("rules")
def test_only_the_same_text_is_a_profile(one_query):
    code = (PlantIndex.code.boosted(1),)
    value = ValueMatch("code", "gr01", text="the rose")
    counted = text("rose", at_least=1)
    for query in (
        text("green rose") | phrase("green rose"),
        text("the rose") | value,
        # Rewriting left the stopword out of the part that counts words.
        counted | Fuzzy("the rose", TITLE) | value,
        counted | value,
    ):
        assert not composed.combines(PlantIndex, query), query
    for query in (
        text("green rose") | phrase("green, rose"),
        text("green rose") | phrase("Green rose"),
        text("rose") | Fuzzy("the rose", TITLE),
        text("the rose") | counted,
        text("rose") | value,
        counted | Fuzzy("the green rose", TITLE),
        text("rose") | Phrase("rose"),
        text("rose") | UserQuery("rose", code),
        text("rose") & phrase("rose"),
    ):
        assert composed.combines(PlantIndex, query), query
    assert not one_query


def test_texts_that_only_look_alike_find_any_of_the_words(one_query):
    """The strict fixture refuses the words as one query, which these
    engines read as all of them."""
    search = plants_for(text("green rose") | phrase("green, rose"))
    assert assert_like_native(search).total == 32
    assert one_query


def test_what_is_left_out_is_only_looked_up_among_the_other_hits(
    one_query, monkeypatch
):
    monkeypatch.setattr(minimum, "MAX_HITS", 8)
    # "green" and "plant" have too many matches to fetch, "rose" has four.
    search = plants_for(text("rose") & ~text("green"))
    assert sorted(ids(search.execute())) == ["00", "30"]
    assert all(spec.query is not None for spec in one_query), "not every document"
    assert len(one_query) == 3
    for query in (
        text("plant") & text("rose"),
        text("rose") & (~text("plant") | text("climbing")),
        ~(~text("rose") | text("green")),
        (text("plant") | text("green")) & phrase("climbing rose"),
    ):
        assert_like_native(plants_for(query))


def test_leaving_out_a_common_word_costs_no_more_than_the_other_hits(one_query):
    # 60 documents have "plant", in batches of 8; four have "rose".
    assert not plants_for(text("rose") & ~text("plant")).execute().total
    assert [len(spec.filters) for spec in one_query] == [0, 0, 1]


def test_leaving_out_a_word_the_other_hits_lack_forgives_no_extra_typos(
    one_query, monkeypatch
):
    """Typesense reads a word as a typo when no filtered document has it."""
    backend = backends["default"]
    execute = backend._execute

    def forgiving(index: Any, spec: SearchSpec) -> Results[Any]:
        found = execute(index, spec)
        return found if found.total else execute(index, replace(spec, query=None))

    monkeypatch.setattr(backend, "_execute", forgiving)
    found = plants_for(text("climbing") & ~text("green")).execute()
    assert sorted(ids(found)) == ["00", "10", "20", "30", "40", "50"]
    assert most_ids(one_query) == 7, "with one that has the word"


def test_combinations_over_too_many_matches_are_refused(one_query, monkeypatch):
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    refused(plants_for(text("plant") | text("rose")), "over 20 matches")
    refused(plants_for(text("plant") & text("green")), "over 20 matches")
    one_query.clear()
    refused(plants_for(~text("rose")), "only leaves out documents, from more than 20")
    refused(plants_for(text("rose") | ~text("climbing")), "only leaves out")
    assert all(spec.query is None and spec.page == 1 for spec in one_query)
    moss = PlantIndex.family == "moss"
    assert_like_native(plants_for(~text("rose")).filter(moss))


def test_typesense_is_never_asked_for_typos_among_fewer_documents(
    one_query, monkeypatch
):
    monkeypatch.setattr(minimum, "MAX_HITS", 20)
    search = plants_for(text("rose") & ~Fuzzy("grean", TITLE))
    if backends["default"].family == "typesense":
        refused(search, "over 20 matches")
    else:
        assert_like_native(search)


def test_only_text_is_combined(one_query):
    near = PlantIndex.looks.nearest((1, 0), k=5)
    for other in (
        near,
        Hybrid(text("rose"), near),
        Pinned(("41",), text("rose")),
        PlantIndex.family == "fern",
        DocumentIds(("41",)),
    ):
        for query in (text("rose") | other, text("rose") & ~other):
            refused(PlantIndex.search().query(query), "combined with other queries")
    assert not one_query, "nothing was sent"


def test_a_hybrid_search_can_have_a_combined_text_side(one_query):
    near = PlantIndex.looks.nearest((1, 0), k=5)
    fused = plants_for(Hybrid(text("rose") & ~text("green"), near)).execute()
    assert set(ids(fused)) == {"00", "30", "01", "02", "03", "04"}
    assert fused.total == 6
    assert one_query


def test_a_text_over_named_fields_stays_one_query(one_query):
    backend = backends["default"]
    code = (PlantIndex.code.boosted(1),)
    profile = Match("rose", TITLE) | Autocomplete("rose", code)
    assert not composed.needed(backend, profile)
    assert minimum.needed(backend, SearchSpec(query=profile)) is False
    for query in (
        Match("rose") | Autocomplete("rose", code),
        Match("rose", TITLE) | UserQuery("rose", code),
        Match("rose", TITLE) | Match("white", TITLE),
        ~Match("rose", TITLE),
    ):
        assert composed.needed(backend, query)
    assert not composed.needed(backends[NATIVE], ~Match("rose"))
    assert not one_query


@pytest.fixture
def rules() -> Iterator[None]:
    previous = synonyms.rules.source, stopwords.rules.source
    registered = list(rewrite.rewriters)
    parsed = synonyms.parse(["green rose, viridiflora"])
    synonyms.rules.source = lambda index, language: parsed
    stopwords.rules.source = lambda index, language: frozenset({"the"})
    yield
    synonyms.rules.source, stopwords.rules.source = previous
    rewrite.rewriters[:] = registered


@pytest.mark.usefixtures("rules")
def test_words_are_split_without_stopwords_and_keep_their_terms_together(one_query):
    backend = backends["default"]
    query = composed.prepared(
        backend, PlantIndex, text("the green rose") | phrase("the rose")
    )
    assert query == Or(
        (
            Or(
                (
                    text("green rose", at_least=1),
                    text("green rose", operator=Operator.AND),
                )
            ),
            phrase("the rose"),
        )
    )
    assert not one_query


def test_hosted_syntax_preserves_required_groups_and_exclusions(one_query):
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported | {Feature.TEXT_USER_SYNTAX},
    )
    typed = UserQuery("white rose or climbing -absent", TITLE)
    ranked = plants_for(typed).without_rewrites()
    assert sorted(ids(ranked.execute())) == ["00", "10", "20", "30", "40", "50"]
    assert sorted(ids(asyncio.run(ranked.aexecute()))) == [
        "00",
        "10",
        "20",
        "30",
        "40",
        "50",
    ]
    assert isinstance(
        plants_for(UserQuery("plant -rose", TITLE)).rewritten().query, UserQuery
    )
    assert not any(isinstance(spec.query, UserQuery) for spec in one_query)


def test_words_past_meilisearchs_limit_are_searched_apart(one_query):
    backend = backends["default"]
    long = " ".join(f"w{number}" for number in range(11))
    every = text(long, operator=Operator.AND)
    typed = UserQuery(long, TITLE)
    apart = backend.family == "meilisearch"
    found = composed.prepared(backend, PlantIndex, ~every)
    assert found == ~(text(long, at_least=11) if apart else every)
    assert (composed.prepared(backend, PlantIndex, ~typed) == ~typed) is not apart


def test_long_standalone_queries_keep_their_final_word_and_relax_only_on_a_miss(
    one_query,
):
    if backends["default"].family != "meilisearch":
        return
    words = "plant " * 10
    strict = text(words + "climbing", operator=Operator.AND)
    expected = ["00", "10", "20", "30", "40", "50"]
    assert sorted(ids(plants_for(strict).execute())) == expected
    assert (
        sorted(ids(asyncio.run(plants_for(replace(strict, relax=True)).aexecute())))
        == expected
    )
    absent = replace(strict, text=words + "absent")
    assert not plants_for(absent).execute().total
    assert (
        plants_for(replace(absent, relax=True)).execute().total
        == PlantIndex.search().execute().total
    )
    for query in (
        text("missing " * 10 + "climbing"),
        Fuzzy("missing " * 10 + "climbing", TITLE),
    ):
        assert sorted(ids(plants_for(query).execute())) == expected


@pytest.mark.usefixtures("one_query")
def test_combined_queries_relax_together():
    strict = text("climbing rose bark", operator=Operator.AND)
    assert not plants_for(strict & ~text("green")).execute().total
    relaxed = replace(strict, relax=True) & ~text("absent")
    assert sorted(ids(plants_for(relaxed).execute())) == ["00", "30"]
