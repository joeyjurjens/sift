import asyncio
import sys
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import InvalidSearch, UnsupportedFeature
from python_sift.query import rewrite
from python_sift.query.nodes import Match
from python_sift.query.search import SearchSpec
from python_sift.results import Results
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


class GuideIndex(sift.Index):
    title = sift.TextField()
    topic = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "guides"


GUIDES = [
    {"id": "g1", "title": "Sea kayaking for beginners", "topic": "water"},
    {"id": "g2", "title": "Forest walks", "topic": "land"},
]


@pytest.fixture(autouse=True)
def documents():
    indexing.update(PlaceIndex, PLACES)
    indexing.update(GuideIndex, GUIDES)


def test_hits_from_both_indexes_merged():
    results = sift.MultiSearch(
        (PlaceIndex.search("sea"), GuideIndex.search("sea"))
    ).execute()
    assert {(hit.index, hit.id) for hit in results} == {
        (PlaceIndex, "1"),
        (PlaceIndex, "2"),
        (PlaceIndex, "4"),
        (GuideIndex, "g1"),
    }
    assert results.total == 4
    # Each search's best hit shares the top: one per index, by rank.
    assert {results.hits[0].index, results.hits[1].index} == {PlaceIndex, GuideIndex}
    assert results.hits[0].score >= results.hits[1].score


def test_weights_favour_a_search():
    results = sift.MultiSearch(
        (PlaceIndex.search("sea"), GuideIndex.search("sea")), weights=(1, 3)
    ).execute()
    assert results.hits[0].index is GuideIndex


def test_each_search_keeps_its_filters_and_facets():
    results = sift.MultiSearch(
        (
            PlaceIndex.search("sea").filter(PlaceIndex.kind == "apartment"),
            GuideIndex.search().facet(GuideIndex.topic.terms()),
        )
    ).execute()
    places = [hit.id for hit in results if hit.index is PlaceIndex]
    assert sorted(places) == ["2", "4"]
    topics = {
        b.value: b.count for b in results.parts[1].facets[GuideIndex.topic].buckets
    }
    assert topics == {"water": 1, "land": 1}


def test_multi_searches_page_and_convert_to_json():
    multi = sift.MultiSearch((PlaceIndex.search(), GuideIndex.search()))
    first, second = multi.page(1, size=4).execute(), multi.page(2, size=4).execute()
    seen = [(hit.index, hit.id) for hit in [*first, *second]]
    assert len(seen) == len(set(seen)) == 6
    data = second.to_json({"guides": ["title"], "sift_conformance_places": ["title"]})
    assert data["totals"] == {"sift_conformance_places": 4, "guides": 2}
    assert {hit["index"] for hit in data["hits"]} <= {
        "guides",
        "sift_conformance_places",
    }


def test_async_runs_them_concurrently():
    results = asyncio.run(
        sift.MultiSearch(
            (PlaceIndex.search("cabin"), GuideIndex.search("forest"))
        ).aexecute()
    )
    assert {hit.id for hit in results} == {"3", "g2"}


@pytest.mark.parametrize("weight", [0, -1, float("inf"), float("nan")])
def test_weights_must_be_positive_and_finite(weight):
    with pytest.raises(ValueError, match="positive and finite"):
        sift.MultiSearch((GuideIndex.search(),), weights=(weight,))


def test_multi_searches_refuse_snapshots_before_opening_them():
    with pytest.raises(InvalidSearch, match="snapshot"):
        sift.MultiSearch((PlaceIndex.search(), GuideIndex.search().snapshot()))


def test_page_end_must_fit_a_python_sequence():
    multi = sift.MultiSearch((GuideIndex.search(),))
    assert not multi.page(sys.maxsize, size=1).execute().hits
    with pytest.raises(InvalidSearch, match="must end"):
        multi.page(sys.maxsize // 2 + 1, size=2)


@pytest.mark.parametrize(
    "weights", [(1, 1, 1), (2, 1, 3), (0.3, 0.1, 1), (5e-324,) * 3]
)
def test_pages_match_a_full_merge_with_ties_and_different_engine_limits(weights):
    indexing.update(
        GuideIndex,
        ({"id": f"{i:04}", "title": "Birds", "topic": "wildlife"} for i in range(501)),
        using=("default", "secondary"),
    )
    searches = (
        GuideIndex.search().facet(GuideIndex.topic.terms()),
        GuideIndex.search().using("secondary").filter(GuideIndex.topic == "wildlife"),
        PlaceIndex.search(),
    )
    expected = sorted(
        (-weights[source] / (60 + rank), source, rank, hit.id)
        for source, search in enumerate(searches)
        for rank, hit in enumerate(search.page(1, size=600).execute(), 1)
    )
    for alias, size in (("default", 37), ("secondary", 73)):
        backend = backends[alias]
        backend.features = replace(
            backend.features, limits=Limits(max_page_size=size, max_total_hits=503)
        )
    multi = sift.MultiSearch(searches, weights=weights)
    actual = []
    for number in range(1, 11):
        page = multi.page(number, size=125).execute()
        assert page.num_pages == 9
        assert page.total == 1008
        assert page.parts[0].facets[GuideIndex.topic].buckets[0].count == 501
        assert len(page) == min(125, max(0, 1008 - (number - 1) * 125))
        actual.extend((-hit.score, hit.search, hit.id) for hit in page)
    assert actual == [(score, source, key) for score, source, _, key in expected]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_deep_pages_fetch_only_first_pages_and_the_pages_covering_the_slice(
    monkeypatch, asynchronous
):
    backend = backends["default"]
    execute = backend._execute
    template = PlaceIndex.search().execute()
    requests: list[tuple[type[sift.Index], int, int]] = []

    def large(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        start = (spec.page - 1) * spec.page_size
        requests.append((index, start, spec.page_size))
        assert spec.page_size <= 11
        if index is GuideIndex:
            return execute(index, spec)
        hits = tuple(
            replace(template.hits[0], id=str(offset))
            for offset in range(start, start + spec.page_size)
        )
        return replace(template, spec=spec, hits=hits, total=10**12)

    monkeypatch.setattr(backend, "_execute", large)
    search = sift.MultiSearch(
        (PlaceIndex.search(), PlaceIndex.search(), GuideIndex.search())
    ).page(1_000_000_001, size=11)
    page = asyncio.run(search.aexecute()) if asynchronous else search.execute()
    assert page.total == 2 * 10**12 + 2
    assert page.num_pages == (page.total + 10) // 11
    start = 11 * 10**9 - len(GUIDES)
    assert [(hit.search, hit.id, hit.score) for hit in page] == [
        (offset % 2, str(offset // 2), 1 / (61 + offset // 2))
        for offset in range(start, start + 11)
    ]
    assert len(requests) <= 7
    assert [r for r in requests if r[0] is GuideIndex] == [(GuideIndex, 0, 11)]
    assert all(
        offset == 0 or offset + size > start // 2 for _, offset, size in requests
    )


def test_only_the_needed_local_ranks_must_fit_the_engine_window():
    backend = backends["default"]
    backend.features = replace(backend.features, limits=Limits(max_total_hits=3))
    multi = sift.MultiSearch((PlaceIndex.search(), GuideIndex.search()))
    assert [(hit.search, hit.id) for hit in multi.page(5, size=1).execute()] == [
        (0, "3")
    ]
    with pytest.raises(UnsupportedFeature, match="beyond 3"):
        multi.page(6, size=1).execute()


@pytest.mark.parametrize("estimate", [1, 100])
def test_an_estimate_cannot_move_a_hit_to_another_page(monkeypatch, estimate):
    backend = backends["default"]
    execute = backend._execute

    def estimated(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        if index is GuideIndex:
            return replace(page, total=estimate, total_is_exact=False)
        return page

    monkeypatch.setattr(backend, "_execute", estimated)
    multi = sift.MultiSearch((PlaceIndex.search(), GuideIndex.search()))
    assert not multi.page(1, size=1).execute().total_is_exact
    assert [hit.id for hit in multi.page(4, size=1).execute()] == ["g2"]
    assert [hit.id for hit in multi.page(5, size=1).execute()] == ["3"]
    for number in (6, 7):
        with pytest.raises(UnsupportedFeature, match="incomplete"):
            multi.page(number, size=1).execute()
        with pytest.raises(UnsupportedFeature, match="incomplete"):
            asyncio.run(multi.page(number, size=1).aexecute())


def test_a_changing_total_cannot_silently_shift_the_page(monkeypatch):
    backend = backends["default"]
    execute = backend._execute

    def changed(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        return replace(page, total=page.total + spec.page - 1)

    monkeypatch.setattr(backend, "_execute", changed)
    with pytest.raises(UnsupportedFeature, match="changing totals"):
        sift.MultiSearch((PlaceIndex.search(),)).page(2, size=2).execute()


def test_nearest_can_return_k_per_shard(monkeypatch):
    backend = backends["default"]
    execute = backend._execute

    def shards(index, spec):
        page = execute(index, replace(spec, query=replace(spec.query, k=4)))
        return replace(page, spec=spec)

    monkeypatch.setattr(backend, "_execute", shards)
    search = PlaceIndex.search().query(PlaceIndex.embedding.nearest([1, 0, 0], k=2))
    expected = [hit.id for hit in search.execute()]
    multi = sift.MultiSearch((search,))
    assert [hit.id for hit in multi.execute()] == expected
    assert [hit.id for hit in multi.page(2, size=2).execute()] == expected[2:]


@pytest.mark.parametrize("kind", ["collapsed", "nearest"])
@pytest.mark.parametrize("number,size", [(2, 6), (2, 4), (15, 1)])
def test_a_short_ranking_leaves_room_for_the_other_search(
    monkeypatch, kind, number, size
):
    indexing.update(
        GuideIndex,
        ({"id": f"{i:02}", "title": "Birds", "topic": "wildlife"} for i in range(20)),
    )
    short = (
        PlaceIndex.search().collapse(PlaceIndex.kind)
        if kind == "collapsed"
        else PlaceIndex.search().query(PlaceIndex.embedding.nearest([1, 0, 0], k=20))
    )
    multi = sift.MultiSearch((short, GuideIndex.search())).page(number, size=size)
    expected = multi.execute()
    backend = backends["default"]
    execute = backend._execute
    if size == 4:
        backend.features = replace(backend.features, limits=Limits(max_page_size=2))

    def candidates(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        if index is PlaceIndex:
            return replace(page, total=100, total_is_exact=kind == "nearest")
        return page

    monkeypatch.setattr(backend, "_execute", candidates)
    for page in (multi.execute(), asyncio.run(multi.aexecute())):
        assert [(hit.search, hit.id, hit.score) for hit in page] == [
            (hit.search, hit.id, hit.score) for hit in expected
        ]
        if number == 15 or size == 6 or kind == "collapsed":
            assert page.total == expected.total
        assert page.total_is_exact == (kind == "nearest")


@pytest.mark.parametrize("delta", [-1, 1])
def test_a_short_first_page_must_match_an_exact_count(monkeypatch, delta):
    backend = backends["default"]
    execute = backend._execute

    def wrong_count(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        return replace(page, total=page.total + delta)

    monkeypatch.setattr(backend, "_execute", wrong_count)
    with pytest.raises(UnsupportedFeature, match="incomplete"):
        sift.MultiSearch((GuideIndex.search(),)).execute()


@pytest.mark.parametrize("raw", [{"search_cutoff": True}, [{"search_cutoff": True}]])
def test_a_cutoff_does_not_prove_the_end_of_a_collapsed_ranking(monkeypatch, raw):
    backend = backends["default"]
    execute = backend._execute

    def cutoff(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        return replace(execute(index, spec), total_is_exact=False, raw=raw)

    monkeypatch.setattr(backend, "_execute", cutoff)
    with pytest.raises(UnsupportedFeature, match="incomplete"):
        sift.MultiSearch((GuideIndex.search().collapse(GuideIndex.topic),)).execute()


@pytest.mark.parametrize("family", ["elasticsearch", "typesense"])
def test_deleting_a_group_between_pages_cannot_skip_the_next_hit(monkeypatch, family):
    backend = backends["default"]
    execute = backend._execute

    def deleted(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        if spec.page == 1:
            indexing.delete(PlaceIndex, ["1"])
        return replace(page, total_is_exact=False)

    monkeypatch.setattr(backend, "family", family)
    monkeypatch.setattr(backend, "_execute", deleted)
    ranked = PlaceIndex.search().collapse(PlaceIndex.kind)
    with pytest.raises(UnsupportedFeature, match="changing totals"):
        sift.MultiSearch((ranked,)).page(2, size=1).execute()


@pytest.mark.parametrize("family", ["elasticsearch", "typesense"])
def test_only_typesense_group_estimates_can_grow_with_depth(
    monkeypatch, cached_backend, family
):
    backend = cached_backend
    execute = backend._execute

    def estimated(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        page = execute(index, spec)
        if spec.collapse:
            return replace(
                page,
                total=min(spec.page * spec.page_size, 3),
                total_is_exact=False,
                raw=None,
            )
        return page

    monkeypatch.setattr(backend, "family", family)
    monkeypatch.setattr(backend, "_execute", estimated)
    mixed = sift.MultiSearch(
        (PlaceIndex.search().collapse(PlaceIndex.kind), GuideIndex.search())
    )
    if family != "typesense":
        with pytest.raises(UnsupportedFeature, match="changing totals"):
            mixed.page(3, size=2).execute()
        return
    for number in (2, 3, 4):
        found = mixed.page(number, size=2).execute()
        assert [hit.id for hit in found] == {2: ["2", "g2"], 3: ["3"], 4: []}[number]
        assert found.total >= min(number * 2, 5)


@pytest.mark.parametrize("wrong_page", [None, 4, 5, 6])
def test_typesense_group_estimates_follow_probe_depth_not_request_order(
    monkeypatch, wrong_page
):
    indexing.update(
        GuideIndex,
        ({"id": str(i), "title": "Birds", "topic": str(i)} for i in range(3)),
    )
    backend = backends["default"]
    execute = backend._execute
    pages = []

    def estimated(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        pages.append(spec.page)
        page = execute(index, spec)
        total = min(spec.page, page.total)
        if spec.page == wrong_page:
            total -= 1
        return replace(page, total=total, total_is_exact=False, raw=None)

    monkeypatch.setattr(backend, "family", "typesense")
    monkeypatch.setattr(backend, "_execute", estimated)
    ranked = GuideIndex.search().collapse(GuideIndex.topic)
    multi = sift.MultiSearch((ranked,)).page(6, size=1)
    if wrong_page is not None:
        with pytest.raises(UnsupportedFeature, match="changing totals"):
            multi.execute()
    else:
        result = multi.execute()
        assert not result.hits and result.total == 5
        assert pages == [1, 6, 4, 5]


@pytest.fixture
def cached_backend():
    class Store:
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

    backend = backends["default"]
    backend.cache = sift.ResultCache(store=Store(), max_staleness=60)
    return backend


@pytest.mark.parametrize("family", ["elasticsearch", "typesense"])
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stale,number,expected", [(1, 2, ["3"]), (3, 3, [])])
def test_a_stale_group_estimate_retries_after_a_deletion(
    monkeypatch, cached_backend, family, asynchronous, stale, number, expected
):
    execute = cached_backend._execute

    def estimated(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        return replace(execute(index, spec), total_is_exact=False)

    monkeypatch.setattr(cached_backend, "family", family)
    monkeypatch.setattr(cached_backend, "_execute", estimated)
    ranked = PlaceIndex.search().collapse(PlaceIndex.kind)
    ranked.page(stale, size=1).execute()
    indexing.delete(PlaceIndex, ["1"])
    multi = sift.MultiSearch((ranked,)).page(number, size=1)
    page = asyncio.run(multi.aexecute()) if asynchronous else multi.execute()
    assert [hit.id for hit in page.parts[0]] == ["2"]
    assert [hit.id for hit in page] == expected
    assert page.total == 2


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stale", [1, 2])
def test_conflicting_cached_pages_retry_every_search_without_cache(
    monkeypatch, cached_backend, asynchronous, stale
):
    backend = cached_backend
    PlaceIndex.search().page(stale, size=2).execute()
    indexing.update(PlaceIndex, [{**PLACES[0], "id": 5}])
    execute = backend._execute
    fresh: list[tuple[type[sift.Index], int]] = []

    def recorded(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        if not spec.cache:
            fresh.append((index, spec.page))
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    multi = sift.MultiSearch((PlaceIndex.search(), GuideIndex.search())).page(3, size=2)
    page = asyncio.run(multi.aexecute()) if asynchronous else multi.execute()
    assert [hit.id for hit in page] == ["3", "4"]
    assert page.total == 7
    assert len(fresh) == 3
    assert set(fresh) == {(PlaceIndex, 1), (GuideIndex, 1), (PlaceIndex, 2)}


@pytest.mark.parametrize("mode", ["plain", "native", "rewriter", "minimum", "nearest"])
def test_extra_pages_skip_facet_counts_only_when_selections_keep_their_meaning(
    monkeypatch, mode
):
    backend = backends["default"]
    execute = backend.execute
    pages: list[SearchSpec] = []
    search = PlaceIndex.search().facet(PlaceIndex.kind.terms().select("apartment"))
    if mode == "native":
        backend.features = replace(
            backend.features,
            supported=backend.features.supported | {Feature.REQUEST_HOOKS},
        )
        search = search.native(lambda request: request)
    elif mode == "rewriter":
        monkeypatch.setattr(rewrite, "rewriters", [lambda index, spec, backend: spec])
    elif mode == "minimum":
        backend.features = replace(
            backend.features,
            supported=backend.features.supported - {Feature.TEXT_MINIMUM_MATCH},
            emulated=backend.features.emulated | {Feature.TEXT_MINIMUM_MATCH},
        )
        search = search.query(Match("sea city", at_least=1))
    elif mode == "nearest":
        search = search.query(PlaceIndex.embedding.nearest([1, 0, 0], k=3))

    def recorded(index: type[sift.Index], spec: SearchSpec) -> Results[Any]:
        pages.append(spec)
        return execute(index, spec)

    expected = search.execute()
    monkeypatch.setattr(backend, "execute", recorded)
    page = sift.MultiSearch((search,)).page(2, size=1).execute()
    assert [hit.id for hit in page] == [expected.hits[1].id]
    assert page.parts[0].facets == expected.facets
    assert pages[0].facets
    assert bool(pages[-1].facets) == (mode != "plain")
