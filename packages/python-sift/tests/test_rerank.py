"""Boosts ranked by sift, compared with a backend that boosts natively."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import rerank
from python_sift.query.nodes import Everything, Match, Pinned
from python_sift.query.search import Search, SearchSpec
from python_sift.results import Results

NATIVE = "secondary"


class TrackIndex(sift.Index):
    title = sift.TextField()
    genre = sift.KeywordField(filterable=True, facetable=True)
    album = sift.KeywordField(null=True, facetable=True)
    plays = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    sound = sift.VectorField(dims=2)

    class Meta:
        name = "tracks"


TRACKS = [
    {
        "id": f"{number:02}",
        "title": "river song" if number % 3 else "river song by the river",
        "genre": ("folk", "jazz", "rock")[number % 3],
        "album": None if number % 7 == 0 else f"album {number % 5}",
        # The most played tracks come last without boosts.
        "plays": number * number,
        "sound": (1.0, number / 10),
    }
    for number in range(1, 26)
]


@pytest.fixture(autouse=True)
def tracks():
    indexing.update(TrackIndex, TRACKS, using=("default", NATIVE))


def emulating(*features: Feature, limits: Limits = Limits()) -> Any:
    """The default backend, without boosts (and ``features``) of its own."""
    backend = backends["default"]
    emulated = {Feature.RANKING_BOOST, *features}
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - emulated,
        emulated=backend.features.emulated | emulated,
        limits=limits,
    )
    return backend


@pytest.fixture
def requests(monkeypatch) -> list[SearchSpec]:
    """The searches the engine gets, seven hits at most in each."""
    backend = emulating(limits=Limits(max_page_size=7))
    sent: list[SearchSpec] = []
    execute = backend._execute

    def recorded(index: Any, spec: SearchSpec) -> Results[Any]:
        sent.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    return sent


def boosted(search: Search[TrackIndex] | None = None) -> Search[TrackIndex]:
    return (search or TrackIndex.search()).boost(TrackIndex.plays)


def ids(results: Results[Any]) -> list[str]:
    return [hit.id for hit in results]


def assert_like_native(search: Search[TrackIndex]) -> None:
    ours, native = search.execute(), search.using(NATIVE).execute()
    assert ids(ours) == ids(native)
    assert ours.total == native.total
    assert ours.total_is_exact
    assert dict(ours.facets) == dict(native.facets)
    again = asyncio.run(search.aexecute())
    assert ids(again) == ids(ours)
    assert again.facets == ours.facets


@pytest.mark.usefixtures("requests")
@pytest.mark.parametrize("text", [None, "river"])
@pytest.mark.parametrize("size", [1, 4, 10, 100])
def test_pages_split_the_native_order_without_gaps_or_repeats(text, size):
    search = boosted(TrackIndex.search(text))
    walked = []
    for number in range(1, 25 // size + 3):
        page = search.page(number, size=size)
        assert_like_native(page)
        walked += ids(page.execute())
    assert walked == ids(search.using(NATIVE).page(1, size=100).execute())
    assert len(set(walked)) == 25


@pytest.mark.parametrize(("size", "limit"), [(4, 26), (6, 26), (7, 26), (5, 25)])
def test_position_cursor_can_reach_the_last_hit_inside_the_window(size, limit):
    emulating(
        Feature.PAGINATION_CURSOR, limits=Limits(max_page_size=7, max_total_hits=limit)
    )
    search = TrackIndex.search().order_by(TrackIndex.plays.desc())
    expected = ids(search.using(NATIVE).page(1, size=100).execute())
    assert [hit.id for hit in search.scan(size=size)] == expected
    before = search.page(3, size=7).execute()
    assert before.next_cursor
    last = asyncio.run(search.page(1, size=size).after(before.next_cursor).aexecute())
    assert ids(last) == expected[21:]
    assert last.page_size == size


def test_changed_cursor_size_can_use_part_of_a_short_final_batch():
    emulating(Feature.PAGINATION_CURSOR)
    search = TrackIndex.search().order_by(TrackIndex.plays.desc())
    expected = ids(search.using(NATIVE).page(1, size=100).execute())
    first = search.page(1, size=11).execute()
    more = search.page(1, size=10).after(first.next_cursor).execute()
    assert ids(more) == expected[11:21]
    assert more.next_cursor
    last = asyncio.run(search.page(1, size=10).after(more.next_cursor).aexecute())
    assert ids(last) == expected[21:]


def test_prime_window_does_not_force_single_hit_scans(requests):
    emulating(
        Feature.PAGINATION_CURSOR, limits=Limits(max_page_size=15, max_total_hits=29)
    )
    search = TrackIndex.search().order_by(TrackIndex.plays.desc())
    expected = ids(search.using(NATIVE).page(1, size=100).execute())
    assert [hit.id for hit in search.scan(size=15)] == expected
    assert [spec.page_size for spec in requests] == [15, 14]
    requests.clear()
    collapsed = search.collapse(TrackIndex.plays)
    assert [hit.id for hit in collapsed.scan(size=15)] == expected
    assert [spec.page_size for spec in requests] == [14, 14]
    requests.clear()
    emulating(limits=Limits(max_page_size=13, max_total_hits=25))
    assert [hit.id for hit in collapsed.scan(size=13)] == expected
    assert [(spec.page, spec.page_size) for spec in requests] == [
        (1, 12),
        (2, 12),
        (25, 1),
    ]


def test_every_page_ranks_the_same_batches(requests):
    boosted().page(1, size=3).execute()
    first = list(requests)
    requests.clear()
    boosted().page(5, size=3).execute()
    assert requests == first
    assert [spec.page for spec in first] == [1, 2, 3, 4]


@pytest.mark.usefixtures("requests")
def test_facets_and_what_is_selected_in_them_hold_in_every_batch():
    genres = TrackIndex.genre.terms(multi=True).select("jazz", "folk")
    plays = TrackIndex.plays.ranges([(None, 400), (400, None)], multi=True)
    for facets in ((genres,), (plays.select((None, 400)),)):
        search = boosted().facet(*facets).page(1, size=100)
        assert search.execute().total > 7
        assert_like_native(search)


def test_facets_are_counted_once(requests):
    boosted().facet(TrackIndex.genre.terms()).execute()
    assert [bool(spec.facets) for spec in requests] == [True, False, False, False]


@pytest.mark.usefixtures("requests")
@pytest.mark.parametrize("size", [2, 100])
def test_boosts_decide_the_best_hit_of_a_group(size):
    search = boosted(TrackIndex.search("river")).collapse(TrackIndex.album)
    for number in (1, 2):
        assert_like_native(search.page(number, size=size))


def test_collapsing_needs_a_backend_that_offers_it():
    backend = emulating()
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {Feature.RESULTS_COLLAPSE},
    )
    with pytest.raises(UnsupportedFeature, match="results.collapse"):
        boosted().collapse(TrackIndex.album).execute()


@pytest.mark.usefixtures("requests")
@pytest.mark.parametrize("query", [Everything(), Match("river")])
def test_pins_lead_and_the_rest_is_boosted(query):
    pinned = Pinned(("03", "missing", "01"), query)
    search = boosted().query(pinned).page(1, size=5)
    results = search.execute()
    assert ids(results)[:2] == ["03", "01"]
    assert [hit.score for hit in results.hits[:2]] == [None, None]
    assert_like_native(search)
    assert_like_native(search.page(2, size=5))


def test_engines_that_score_no_hit_without_text_still_boost(monkeypatch):
    backend = emulating()
    execute = backend._execute

    def unscored(index: Any, spec: SearchSpec) -> Results[Any]:
        found = execute(index, spec)
        return replace(
            found, hits=tuple(replace(hit, score=None) for hit in found.hits)
        )

    monkeypatch.setattr(backend, "_execute", unscored)
    search = boosted().query(Pinned(("01",), Everything())).page(1, size=3)
    assert ids(search.execute()) == ["01", "25", "24"]


@pytest.mark.usefixtures("requests")
def test_only_leaves_the_fields_read_for_ranking_out():
    search = boosted(TrackIndex.search("river")).only(TrackIndex.title)
    for found in (search, search.collapse(TrackIndex.album)):
        hit = found.execute().hits[0]
        assert hit.doc.title
        assert hit.doc.plays is None
        assert hit.doc.album is None


@pytest.mark.usefixtures("requests")
def test_vector_searches_rank_the_nearest():
    nearest = TrackIndex.search().query(TrackIndex.sound.nearest((1, 0), k=10))
    results = boosted(nearest).execute()
    assert ids(results) == [f"{number:02}" for number in range(10, 0, -1)]
    assert results.total == 10


@pytest.mark.usefixtures("requests")
def test_vector_batches_select_from_the_same_nearest_neighbors():
    nearest = TrackIndex.search().query(TrackIndex.sound.nearest((1, 0), k=14))
    chosen = nearest.facet(TrackIndex.genre.terms(multi=True).select("folk", "jazz"))
    assert_like_native(boosted(chosen))


def test_cursors_walk_the_boosted_order_once():
    emulating(
        Feature.PAGINATION_CURSOR,
        Feature.PAGINATION_CURSOR_BY_RELEVANCE,
        limits=Limits(max_page_size=7),
    )
    everything = ids(boosted().using(NATIVE).page(1, size=100).execute())
    assert ids(boosted().page(1, size=100).execute()) == everything
    for size in (3, 7):
        assert [hit.id for hit in boosted().scan(size=size)] == everything
        snapshot = boosted().snapshot()
        assert [hit.id for hit in snapshot.scan(size=size)] == everything


def test_more_matches_than_the_budget_are_refused_after_one_batch(
    monkeypatch, requests
):
    monkeypatch.setattr(rerank, "MAX_HITS", 21)
    with pytest.raises(UnsupportedFeature, match=r"over 21 matches.*filters"):
        boosted().execute()
    assert len(requests) == 1
    with pytest.raises(UnsupportedFeature, match="over 21"):
        asyncio.run(boosted().aexecute())
    with pytest.raises(UnsupportedFeature, match="over 21"):
        boosted().snapshot().page(1, size=5).execute()
    assert_like_native(boosted().filter(TrackIndex.genre == "jazz"))


def test_an_estimated_total_is_refused(monkeypatch):
    backend = emulating()
    execute = backend._execute
    monkeypatch.setattr(
        backend,
        "_execute",
        lambda index, spec: replace(execute(index, spec), total_is_exact=False),
    )
    with pytest.raises(UnsupportedFeature, match="inexact total"):
        boosted().execute()


@pytest.mark.parametrize("batch", [4, 10, 1000])
def test_batches_stay_within_the_engines_own_limit(monkeypatch, batch):
    monkeypatch.setattr(rerank, "BATCH", batch)
    emulating(limits=Limits(max_total_hits=26))
    assert_like_native(boosted().page(1, size=5))
    folk = TrackIndex.genre == "folk"
    assert_like_native(boosted().filter(folk).page(1, size=3))
    emulating(limits=Limits(max_total_hits=24))
    with pytest.raises(UnsupportedFeature, match=r"max_total_hits \(24\)"):
        boosted().execute()


@pytest.mark.parametrize("writes", [1, 100])
def test_a_write_between_batches_never_drops_or_repeats_a_hit(monkeypatch, writes):
    """It starts over once, and says so when the matches keep changing."""
    backend = emulating(limits=Limits(max_page_size=7))
    execute = backend._execute
    left = [f"{number:02}" for number in range(1, writes + 1)]

    def written_to(index: Any, spec: SearchSpec) -> Results[Any]:
        found = execute(index, spec)
        if spec.page == 1 and left:
            backend.delete(index, [left.pop(0)]).wait()
        return found

    monkeypatch.setattr(backend, "_execute", written_to)
    search = boosted().page(1, size=100)
    if writes == 1:
        results = search.execute()
        assert results.total == len(results) == len(set(ids(results))) == 24
    else:
        with pytest.raises(UnsupportedFeature, match="while the matches change"):
            search.execute()


def test_batches_cached_before_a_write_are_read_again():
    class Store:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}

        def get(self, key: str) -> Any:
            return self.data.get(key)

        def set(self, key: str, value: Any, timeout: float | None) -> None:
            self.data[key] = value

    backend = emulating(limits=Limits(max_page_size=7))
    store: Any = Store()
    backend.cache = sift.ResultCache(store=store)
    search = boosted().page(1, size=100)
    search.execute()
    # The second batch expired, and another process deleted a document.
    second = next(
        key
        for key, value in store.data.items()
        if isinstance(value, Results) and value.spec.page == 2
    )
    del store.data[second]
    del backend.store["tracks"]["01"]
    results = search.execute()
    assert results.total == len(results) == 24
