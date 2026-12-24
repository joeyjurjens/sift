import asyncio
from collections.abc import Callable, Iterable
from dataclasses import replace
from itertools import product
from typing import Any

import pytest

import python_sift as sift
from python_sift import grouping, indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import FieldError, InvalidSearch, UnsupportedFeature
from python_sift.grouping import (
    GroupedResults,
    _turns,
    adiversify,
    agroup_hits,
    diversify,
    group_hits,
)
from python_sift.query import curation, rewrite
from python_sift.query.nodes import Match, Nearest, Pinned
from python_sift.query.search import Search, SearchSpec
from python_sift.results import Bucket, Results
from python_sift.schema.embedders import FunctionEmbedder

embedded: list[str] = []


def embed(texts: list[str]) -> list[list[float]]:
    embedded.extend(texts)
    return [[1.0, 0.0] for _ in texts]


class Edition(sift.Object):
    medium = sift.KeywordField(filterable=True, facetable=True)
    language = sift.KeywordField(filterable=True, facetable=True)


class BookIndex(sift.Index):
    title = sift.TextField()
    series = sift.KeywordField(null=True, filterable=True, facetable=True)
    shelf = sift.KeywordField(
        facetable=True, translate=sift.Translate(languages=("en", "nl"))
    )
    genres = sift.ListField(sift.KeywordField(), facetable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    meaning = sift.VectorField(
        dims=2, embedder=FunctionEmbedder(embed, dims=2), embed_from=["title"]
    )
    editions = sift.NestedField(Edition)

    class Meta:
        name = "grouped_books"


SERIES = ("dune", "dune", "dune", "narnia", None, "narnia", "dune", "emma", None)
"""The books' series in order of price, so ordering by price has runs."""


def book(number: int, series: str | None) -> dict[str, Any]:
    return {
        "id": f"{number:02}",
        "title": "A long story",
        "series": series,
        "shelf_en": "Classics" if series == "emma" else "Fiction",
        "shelf_nl": "Klassiekers" if series == "emma" else "Fictie",
        "genres": ["novel"],
        "price": number,
        "meaning": (1.0, number / 10),
        "editions": [
            {"medium": "paper", "language": "en" if number % 2 else "nl"},
            {"medium": "audio", "language": "nl"},
        ],
    }


@pytest.fixture(autouse=True)
def books():
    indexing.update(BookIndex, [book(n, s) for n, s in enumerate(SERIES, start=1)])
    embedded.clear()


def by_price() -> Search[BookIndex]:
    return BookIndex.search("story").order_by(BookIndex.price.asc())


def ids(hits: Iterable[Any]) -> list[str]:
    return [hit.id for hit in hits]


def shape(found: GroupedResults[Any]) -> list[tuple[Any, int, list[str]]]:
    return [(group.value, group.total, ids(group.hits)) for group in found]


def limited(**limits: int) -> None:
    backend = backends["default"]
    backend.features = replace(backend.features, limits=Limits(**limits))


def recording(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[int, Results[Any]], Results[Any]] = lambda number, found: found,
) -> list[SearchSpec]:
    """The searches the engine runs, each result passed through ``change``
    with the number of the search."""
    backend = backends["default"]
    execute = backend._execute
    ran: list[SearchSpec] = []

    def record(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        ran.append(spec)
        return change(len(ran), execute(index, spec))

    monkeypatch.setattr(backend, "_execute", record)
    return ran


ALL_GROUPS = [
    ("dune", 4, ["01", "02"]),
    ("narnia", 2, ["04", "06"]),
    (None, 1, ["05"]),
    ("emma", 1, ["08"]),
    (None, 1, ["09"]),
]
DIVERSIFIED = ["01", "04", "05", "08", "09", "02", "06", "03", "07"]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_groups_have_their_best_hits_and_exact_totals(asynchronous):
    search = by_price()
    found = (
        asyncio.run(agroup_hits(search, BookIndex.series, hits_per_group=2))
        if asynchronous
        else group_hits(search, BookIndex.series, hits_per_group=2)
    )
    assert shape(found) == ALL_GROUPS
    assert found.total == 5
    assert found.results.total == 9
    assert ids(found.results) == ["01", "02", "04", "06", "05", "08", "09"]


def test_pages_count_groups():
    pages = [
        group_hits(by_price().page(n, size=2), BookIndex.series, hits_per_group=2)
        for n in (1, 2, 3, 4)
    ]
    assert [group for page in pages for group in shape(page)] == ALL_GROUPS
    assert [len(page) for page in pages] == [2, 2, 1, 0]
    assert {(page.total, page.num_pages) for page in pages} == {(5, 3)}
    assert [page.has_next for page in pages] == [True, True, False, False]
    assert [page.has_previous for page in pages] == [False, True, True, True]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_diversified_values_take_turns(asynchronous):
    search = by_price()
    found = (
        asyncio.run(adiversify(search, BookIndex.series))
        if asynchronous
        else diversify(search, BookIndex.series)
    )
    assert ids(found) == DIVERSIFIED
    assert found.total == 9


def test_diversified_pages_are_cut_from_one_order():
    pages = [diversify(by_price().page(n, size=4), BookIndex.series) for n in (1, 2, 3)]
    assert [doc_id for page in pages for doc_id in ids(page)] == DIVERSIFIED
    assert [page.num_pages for page in pages] == [3, 3, 3]
    assert pages[0].next_cursor is None, "it would continue the engine's order"


def test_filters_facets_highlights_and_only_are_kept():
    search = (
        by_price()
        .filter(BookIndex.price > 1)
        .facet(BookIndex.series.terms(multi=True).select("dune", "emma"))
        .highlight(BookIndex.title)
        .only(BookIndex.price)
    )
    grouped = group_hits(search, BookIndex.series, hits_per_group=1)
    assert shape(grouped) == [("dune", 3, ["02"]), ("emma", 1, ["08"])]
    for results in (grouped.results, diversify(search, BookIndex.series)):
        assert results.facets[BookIndex.series].buckets[:2] == (
            Bucket("dune", 3, True),
            Bucket("narnia", 2, False),
        )
        assert results.hits[0].highlights == {"title": ("A long <mark>story</mark>",)}
        assert results.hits[0].doc.price == 2
        assert results.hits[0].doc.series is None, "only() left it out"
        assert results.query_text == "story"


def test_pick_within_keeps_its_counts_and_matched_elements():
    editions = BookIndex.editions
    search = (
        by_price()
        .pick_within(editions)
        .facet(
            editions.medium.terms(multi=True).select("paper"),
            editions.language.terms(multi=True).select("en"),
        )
    )
    facets = search.execute().facets
    limited(max_page_size=2)
    found = group_hits(search, BookIndex.series)
    assert shape(found) == [
        ("dune", 3, ["01", "03", "07"]),
        (None, 1, ["05"]),
        (None, 1, ["09"]),
    ]
    assert found.results.facets == facets
    (edition,) = found.groups[0].hits[0].matched["editions"]
    assert (edition.medium, edition.language) == ("paper", "en")


def test_groups_read_the_language_of_the_search():
    found = group_hits(by_price().language("nl"), BookIndex.shelf)
    assert [(group.value, group.total) for group in found] == [
        ("Fictie", 8),
        ("Klassiekers", 1),
    ]


@pytest.fixture
def curated():
    yield curation.rules.use
    curation.rules.source = None
    if curation.rules in rewrite.rewriters:
        rewrite.rewriters.remove(curation.rules)


def test_curated_pins_keep_their_places_and_count_as_turns(curated):
    curated(lambda index, language: [curation.Curation("story", pinned=("07", "03"))])
    found = diversify(BookIndex.search("story"), BookIndex.series)
    # Dune had two turns, so its next one comes after everyone's second.
    assert ids(found) == ["07", "03", "04", "05", "08", "09", "06", "01", "02"]
    grouped = group_hits(BookIndex.search("story"), BookIndex.series)
    assert shape(grouped)[0] == ("dune", 4, ["07", "03", "01"])


@pytest.mark.parametrize(
    ("pins", "expected"),
    [
        # 01 and 02 stay before 03, which has the same series.
        (("03",), ["01", "02", "03", "04", "05", "08", "09", "06", "07"]),
        (("02", "06"), ["01", "02", "05", "04", "08", "06", "09", "03", "07"]),
        # 09 waits for no one; the others keep turning around it.
        (("09",), ["01", "04", "05", "08", "02", "06", "03", "07", "09"]),
    ],
)
def test_pins_in_an_order_by_a_field_keep_places_and_series_in_order(pins, expected):
    search = by_price().query(Pinned(pins, Match("story")))
    assert ids(diversify(search, BookIndex.series)) == expected


def test_turns_never_move_a_pin_or_reorder_a_group():
    for size in range(1, 6):
        for groups in product("abc", repeat=size):
            for chosen in product((False, True), repeat=size):
                pinned = {n for n, pin in enumerate(chosen) if pin}
                order = _turns(groups, pinned)
                assert sorted(order) == list(range(size))
                assert all(order[position] == position for position in pinned)
                for group in set(groups):
                    own = [n for n in order if groups[n] == group]
                    assert own == sorted(own), (groups, pinned)


def test_every_match_is_fetched_in_batches_within_the_engine_limits(monkeypatch):
    limited(max_page_size=4, max_total_hits=9)
    ran = recording(monkeypatch)
    search = by_price().facet(BookIndex.series.terms().select("dune", "narnia"))
    found = group_hits(search.page(1, size=1), BookIndex.series, hits_per_group=9)
    assert shape(found) == [("dune", 4, ["01", "02", "03", "07"])]
    assert found.total == 2
    assert [(spec.page, spec.page_size) for spec in ran] == [(1, 3), (2, 3)]
    assert [bool(spec.facets) for spec in ran] == [True, False], "counted once"
    ran.clear()
    assert ids(diversify(by_price(), BookIndex.series)) == DIVERSIFIED
    assert [(spec.page, spec.page_size) for spec in ran] == [(1, 3), (2, 3), (3, 3)]


def test_a_remainder_never_reaches_past_the_engine_limit(monkeypatch):
    limited(max_page_size=5, max_total_hits=11)
    ran = recording(monkeypatch)
    indexing.update(BookIndex, [book(10, "dune"), book(11, "emma")])
    assert group_hits(by_price(), BookIndex.series).results.total == 11
    assert max(spec.page * spec.page_size for spec in ran) == 11


@pytest.mark.parametrize("grouped", [group_hits, diversify])
def test_too_many_matches_are_refused_after_one_batch(monkeypatch, grouped):
    limited(max_total_hits=8)
    ran = recording(monkeypatch)
    with pytest.raises(UnsupportedFeature, match=r"over 8 matches.*max_total_hits"):
        grouped(by_price(), BookIndex.series)
    assert len(ran) == 1


def test_at_most_ten_thousand_matches_are_grouped(monkeypatch):
    assert grouping.MAX_HITS == 10_000
    recording(monkeypatch, lambda number, found: replace(found, total=10_001))
    with pytest.raises(UnsupportedFeature, match="over 10000 matches"):
        group_hits(by_price(), BookIndex.series)


@pytest.mark.parametrize("inexact", [1, 2])
def test_an_estimated_total_is_refused_in_any_batch(monkeypatch, inexact):
    limited(max_page_size=5)
    recording(
        monkeypatch,
        lambda number, found: replace(found, total_is_exact=number != inexact),
    )
    with pytest.raises(UnsupportedFeature, match="inexact total"):
        group_hits(by_price(), BookIndex.series)


def shifted(found: Results[Any]) -> Results[Any]:
    return replace(found, total=found.total + 1)


def cut_short(found: Results[Any]) -> Results[Any]:
    return replace(found, hits=found.hits[:-1])


def repeated(found: Results[Any]) -> Results[Any]:
    return replace(found, hits=(found.hits[0],) * len(found.hits))


@pytest.mark.parametrize("disturbed", [shifted, cut_short, repeated])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_batches_that_disagree_are_read_again_once(
    monkeypatch, disturbed, asynchronous
):
    limited(max_page_size=5)

    def group() -> GroupedResults[Any]:
        if asynchronous:
            return asyncio.run(
                agroup_hits(by_price(), BookIndex.series, hits_per_group=2)
            )
        return group_hits(by_price(), BookIndex.series, hits_per_group=2)

    with monkeypatch.context() as patches:
        ran = recording(
            patches, lambda number, found: disturbed(found) if number == 2 else found
        )
        assert shape(group()) == ALL_GROUPS
        assert [spec.cache for spec in ran] == [True, True, False, False]
    with monkeypatch.context() as patches:
        ran = recording(
            patches, lambda number, found: found if number % 2 else disturbed(found)
        )
        with pytest.raises(UnsupportedFeature, match="changing matches"):
            group()
        assert len(ran) == 4


class DictStore:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, value: Any, timeout: float | None) -> None:
        self.data[key] = value

    async def aget(self, key: str) -> Any:
        return self.get(key)

    async def aset(self, key: str, value: Any, timeout: float | None) -> None:
        self.set(key, value, timeout)


def test_a_batch_cached_before_a_write_is_read_again():
    limited(max_page_size=5)
    store = DictStore()
    backends["default"].cache = sift.ResultCache(store=store, max_staleness=3600)
    group_hits(by_price(), BookIndex.series)
    store.data.popitem()  # the second batch expires before the first
    indexing.delete(BookIndex, ["09"])
    found = group_hits(by_price(), BookIndex.series, hits_per_group=2)
    assert shape(found) == ALL_GROUPS[:-1]


def test_results_are_from_the_cache_when_every_batch_is():
    limited(max_page_size=5)
    store = DictStore()
    backends["default"].cache = sift.ResultCache(store=store)

    def cached() -> bool:
        return group_hits(by_price(), BookIndex.series).results.from_cache

    assert not cached()
    assert cached()
    store.data.popitem()
    assert not cached(), "only the first batch was"
    assert diversify(by_price(), BookIndex.series).from_cache


def test_a_ranking_sift_makes_itself_is_made_once(monkeypatch):
    search = BookIndex.search("story").boost(BookIndex.price)
    native = shape(group_hits(search, BookIndex.series))
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {Feature.RANKING_BOOST},
        emulated=backend.features.emulated | {Feature.RANKING_BOOST},
        limits=Limits(max_page_size=5),
    )
    ran = recording(monkeypatch)
    assert shape(group_hits(search, BookIndex.series)) == native
    assert len(ran) == 2


@pytest.mark.parametrize("asynchronous", [False, True])
def test_hybrid_searches_group_their_merged_ranking(monkeypatch, asynchronous):
    search = BookIndex.search().hybrid(
        "story", Nearest("meaning", (1.0, 0.0), k=9), semantic_ratio=0.8
    )
    ranked = ids(search.execute())
    limited(max_page_size=5)
    ran = recording(monkeypatch)
    found = (
        asyncio.run(agroup_hits(search, BookIndex.series, hits_per_group=9))
        if asynchronous
        else group_hits(search, BookIndex.series, hits_per_group=9)
    )
    assert found.results.total == 9
    dune = [doc_id for doc_id in ranked if doc_id in {"01", "02", "03", "07"}]
    assert ("dune", 4, dune) in shape(found)
    assert len(ran) == 4, "two batches per side"


def test_grouping_a_vector_only_hybrid_ignores_text_matches():
    search = BookIndex.search().hybrid(
        "story", Nearest("meaning", (1.0, 0.0), k=2), semantic_ratio=1
    )
    assert group_hits(search, BookIndex.series).results.total == 2


def test_text_is_embedded_once_for_all_batches():
    limited(max_page_size=2)
    search = BookIndex.search().query(BookIndex.meaning.nearest_text("saga", k=9))
    assert group_hits(search, BookIndex.series).results.total == 9
    assert embedded == ["saga"]


def test_a_selection_narrows_the_nearest_hits_in_every_batch(monkeypatch):
    search = (
        BookIndex.search()
        .query(Nearest("meaning", (1.0, 0.0), k=6))
        .facet(
            BookIndex.series.terms(multi=True).select("dune"),
            BookIndex.price.stats(),
        )
    )
    # The fourth book ranks outside the first six before filtering by series.
    expected = ["01", "02", "03", "07"]
    assert ids(search.execute()) == expected
    limited(max_page_size=2)
    ran = recording(monkeypatch)
    found = group_hits(search, BookIndex.series)
    assert shape(found) == [("dune", 4, expected[:3])]
    assert set(found.results.facets) == {"series", "price"}
    series = found.results.facets[BookIndex.series]
    assert next(b.count for b in series.buckets if b.selected) == 3
    assert all(spec.filters for spec in ran if spec.page == 2)
    assert ids(diversify(search, BookIndex.series)) == expected


def test_native_hooks_get_the_same_request_for_every_batch(monkeypatch):
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported | {Feature.REQUEST_HOOKS},
        limits=Limits(max_page_size=2),
    )
    search = (
        by_price()
        .facet(BookIndex.series.terms().select("dune"), BookIndex.price.stats())
        .native(lambda request: request)
    )
    ran = recording(monkeypatch)
    assert group_hits(search, BookIndex.series).results.total == 4
    assert [spec.page for spec in ran] == [1, 2]
    assert replace(ran[1], page=1) == ran[0]
    assert ran[1].native == ran[0].native


def test_exact_boosts_compare_with_the_typed_text():
    indexing.update(
        BookIndex,
        [{**book(10, "dune"), "title": "Emma"}, {**book(11, "emma"), "title": "Emma"}],
    )
    limited(max_page_size=1)
    search = BookIndex.search("emma")
    boosted = search.boost_exact(BookIndex.series, factor=5)
    assert ids(diversify(search, BookIndex.series)) == ["10", "11"]
    assert ids(diversify(boosted, BookIndex.series)) == ["11", "10"]
    assert shape(group_hits(boosted, BookIndex.series)) == [
        ("emma", 1, ["11"]),
        ("dune", 1, ["10"]),
    ]


def test_searches_that_page_otherwise_or_are_collapsed_are_refused(monkeypatch):
    ran = recording(monkeypatch)
    cursor = by_price().page(1, size=1).execute().next_cursor
    ran.clear()
    refused = {
        "after": by_price().after(cursor),
        "snapshot": by_price().snapshot(),
        "collapse": by_price().collapse(BookIndex.series),
    }
    for name, search in refused.items():
        for grouped in (group_hits, diversify):
            with pytest.raises(InvalidSearch, match=name):
                grouped(search, BookIndex.series)
    assert not ran


def test_only_fields_that_collapse_takes_can_group():
    for field in (BookIndex.title, BookIndex.genres, BookIndex.editions.medium):
        with pytest.raises(FieldError):
            group_hits(by_price(), field)
    with pytest.raises(ValueError, match="hits_per_group"):
        group_hits(by_price(), BookIndex.series, hits_per_group=0)
