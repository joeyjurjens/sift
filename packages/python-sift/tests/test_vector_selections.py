"""Selections and pins of vector searches: what each engine request asks."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.backends.meilisearch.schema import to_meili
from python_sift.explain import explain
from python_sift.query import range_selection
from python_sift.query.cursor import Snapshot
from python_sift.results import Bucket
from python_sift.schema.embedders import FunctionEmbedder
from python_sift.testing import PLACES, ConformancePlaceIndex
from python_sift.testing.base import ids

embedded: list[str] = []


def embed(texts):
    embedded.extend(texts)
    return [(1.0, 0.0) for _ in texts]


class RugIndex(sift.Index):
    title = sift.TextField()
    colour = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    look = sift.VectorField(embedder=FunctionEmbedder(embed, dims=2))

    class Meta:
        name = "rugs"


COLOURS = ("red", "blue", "blue", "green", "red", "grey", "blue", "pink")
RUGS = [
    {
        "id": f"{n}",
        "title": "wool rug" if n % 2 else "silk rug",
        "colour": colour,
        "price": 10 * n,
        "look": (10.0, float(n)),
    }
    for n, colour in enumerate(COLOURS)
]


@pytest.fixture
def backend():
    indexing.update(RugIndex, RUGS)
    embedded.clear()
    return backends["default"]


@pytest.fixture
def ran(backend, monkeypatch) -> list[Any]:
    """The searches that reach the engine."""
    asked: list[Any] = []
    execute = backend._execute

    def recorded(index, spec):
        asked.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    return asked


def nearest(k: int) -> sift.Search[RugIndex]:
    return RugIndex.search().query(RugIndex.look.nearest((1, 0), k=k))


def pinned(*pins: str, k: int = 3) -> sift.Search[RugIndex]:
    return RugIndex.search().query(
        sift.Pinned(pins, RugIndex.look.nearest((1, 0), k=k))
    )


def test_only_multi_select_facets_take_a_search_of_their_own(ran):
    blue = RugIndex.colour.terms().select("blue")
    assert ids(nearest(2).facet(blue)) == ["1", "2"]
    assert len(ran) == 1
    either = RugIndex.colour.terms(multi=True).select("blue")
    assert ids(nearest(2).facet(either, RugIndex.price.stats())) == ["1", "2"]
    main, own = ran[1:]
    assert [facet.field for facet in main.facets] == ["price"]
    assert [facet.field for facet in own.facets] == ["colour"]
    assert main.filters and not own.filters


def test_text_searches_leave_selected_values_to_the_engine(ran):
    either = RugIndex.colour.terms(multi=True).select("blue")
    assert len(RugIndex.search("rug").facet(either).execute()) == 3
    (asked,) = ran
    assert asked.facets == (either,) and not asked.filters


def test_cursors_page_the_selected_neighbours(backend):
    either = RugIndex.colour.terms(multi=True).select("blue", "pink")
    ranked = nearest(3).facet(either).page(1, size=2)
    first = ranked.execute()
    following = ranked.after(first.next_cursor).execute()
    assert [hit.id for hit in (*first, *following)] == ["1", "2", "6"]
    assert first.total == following.total == 3
    assert following.facets == first.facets


def test_a_rare_selected_value_past_every_list_is_refused(backend, monkeypatch):
    monkeypatch.setattr(range_selection, "MAX_VALUES", 2)
    either = RugIndex.colour.terms(size=1, multi=True).select("pink")
    with pytest.raises(sift.UnsupportedFeature, match="outside the first 2"):
        nearest(8).facet(either).execute()


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_value_counts_follow_the_hits_snapshot(backend, monkeypatch, mode, fails):
    used: list[str | None] = []
    closed: list[str | None] = []
    execute = backend._execute
    features = backend.features
    backend.features = replace(
        features, supported=features.supported | {Feature.PAGINATION_SNAPSHOT}
    )

    def recorded(index, spec):
        used.append(spec.snapshot.id)
        if fails and len(used) == 3:
            raise ConnectionError("down")
        latest = replace(spec.snapshot, id=f"pit-{len(used)}")
        return replace(execute(index, spec), spec=replace(spec, snapshot=latest))

    monkeypatch.setattr(backend, "_execute", recorded)
    monkeypatch.setattr(backend, "close_snapshot", lambda s: closed.append(s.id))
    # The second count asks for a longer list, to find the rare value.
    either = RugIndex.colour.terms(size=1, multi=True).select("pink")
    search = nearest(8).facet(either).snapshot()

    def execute_search():
        return search.execute() if mode == "sync" else asyncio.run(search.aexecute())

    if fails:
        with pytest.raises(ConnectionError, match="down"):
            execute_search()
        assert closed == ["pit-2"]
        return
    found = execute_search()
    assert used == [None, "pit-1", "pit-2"] and closed == []
    assert found.spec.snapshot == Snapshot(id="pit-3")
    assert found.facets["colour"].buckets == (
        Bucket("blue", 3),
        Bucket("pink", 1, True),
    )


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("batch", [2, None])
@pytest.mark.parametrize("family", ["meilisearch", "typesense"])
def test_merged_pins_give_what_an_engine_that_pins_gives(
    backend, monkeypatch, mode, batch, family
):
    colour, price = RugIndex.colour, RugIndex.price
    bands = price.ranges([(None, 30), (30, None)], multi=True, stats=True)
    plain = pinned("7", "gone", "1", "5")
    searches = [
        plain,
        pinned("7", "0", k=20),
        plain.filter(price < 60),
        plain.collapse(colour),
        plain.boost(price, weight=2),
        plain.facet(colour.terms(size=2), price.histogram(interval=20)),
        plain.facet(colour.terms().select("blue"), price.stats()),
        plain.facet(
            colour.terms(size=1, multi=True).select("blue", "pink"),
            bands.select((30, None)),
        ),
        plain.facet(bands.select((None, 30))).collapse(colour),
    ]

    def outcome(search):
        pages = []
        for number in range(1, 5):
            page = search.page(number, size=2)
            found = page.execute() if mode == "sync" else asyncio.run(page.aexecute())
            facets = {name: found.facets[name] for name in found.facets}
            pages.append(([hit.id for hit in found], found.total, facets))
        return pages

    expected = [outcome(search) for search in searches]
    backend.features = replace(backend.features, limits=Limits(max_page_size=batch))
    values = [search.facet_values(colour, "b") for search in searches]
    monkeypatch.setattr(backend, "family", family)
    assert [outcome(search) for search in searches] == expected
    assert [search.facet_values(colour, "b") for search in searches] == values


def test_merged_pins_embed_the_text_once(backend, monkeypatch):
    monkeypatch.setattr(backend, "family", "meilisearch")
    query = sift.Pinned(("7",), RugIndex.look.nearest_text("woven", k=2))
    either = RugIndex.colour.terms(multi=True).select("blue")
    assert ids(RugIndex.search().query(query).facet(either)) == ["1", "2"]
    assert embedded == ["woven"]


@pytest.mark.parametrize("family", ["meilisearch", "typesense"])
def test_merged_pins_refuse_hooks_that_would_miss_the_pins(
    backend, ran, monkeypatch, family
):
    supported = backend.features.supported | {Feature.REQUEST_HOOKS}
    backend.features = replace(backend.features, supported=supported)
    monkeypatch.setattr(backend, "family", family)
    query = sift.Pinned(("7",), RugIndex.look.nearest_text("woven", k=2))
    hooked = RugIndex.search().query(query).native(lambda request: request)
    for search in (hooked, hooked.facet(RugIndex.colour.terms())):
        with pytest.raises(sift.UnsupportedFeature, match="hooks on nearest"):
            search.execute()
    with pytest.raises(sift.UnsupportedFeature, match="hooks on nearest"):
        hooked.facet_values(RugIndex.colour, "b")
    assert not ran and not embedded


def test_merged_pins_stay_within_the_result_window(backend, ran, monkeypatch):
    monkeypatch.setattr(backend, "family", "meilisearch")
    backend.features = replace(backend.features, limits=Limits(max_total_hits=4))
    assert ids(pinned("7", "6", "5", "4", k=2).page(1, size=4)) == ["7", "6", "5", "4"]
    # A full window can't be told from one that was cut off.
    assert [spec.page_size for spec in ran if spec.query is None] == [3, 1]
    ran.clear()
    with pytest.raises(sift.UnsupportedFeature, match="more than 4 documents"):
        pinned("7", "6", "5", "4", "3", k=2).page(1, size=4).execute()
    assert not ran


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("problem", ["inexact", "short", "repeated", "unrelated"])
def test_an_incomplete_pin_lookup_is_refused(backend, monkeypatch, mode, problem):
    execute = backend._execute

    def cut(index, spec):
        found = execute(index, spec)
        if spec.query is not None:
            return found
        first, *rest = found.hits
        return {
            "inexact": replace(found, total_is_exact=False),
            "short": replace(found, hits=(first,)),
            "repeated": replace(found, hits=(first, first)),
            "unrelated": replace(found, hits=(replace(first, id="0"), *rest)),
        }[problem]

    monkeypatch.setattr(backend, "_execute", cut)
    monkeypatch.setattr(backend, "family", "meilisearch")
    search = pinned("7", "6")
    with pytest.raises(sift.UnsupportedFeature, match="incomplete lookup"):
        search.execute() if mode == "sync" else asyncio.run(search.aexecute())


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("family", ["meilisearch", "typesense"])
def test_missing_neighbours_are_refused_with_pins(backend, monkeypatch, mode, family):
    execute = backend._execute

    def short(index, spec):
        found = execute(index, spec)
        return found if spec.query is None else replace(found, hits=found.hits[:1])

    monkeypatch.setattr(backend, "_execute", short)
    monkeypatch.setattr(backend, "family", family)
    plain = pinned("7", k=2)
    for search in (plain, plain.facet(RugIndex.colour.terms())):
        with pytest.raises(sift.UnsupportedFeature, match="fewer nearest vectors"):
            search.execute() if mode == "sync" else asyncio.run(search.aexecute())
    with pytest.raises(sift.UnsupportedFeature, match="fewer nearest vectors"):
        plain.facet_values(RugIndex.colour, "b")


def test_merged_pins_are_told_from_neighbours(backend, monkeypatch):
    monkeypatch.setattr(backend, "family", "meilisearch")
    search = pinned("7", "1", k=2)
    explained = explain(search, hits=True).hits
    assert explained is not None
    assert [hit.pinned for hit in explained] == [True, True, False]
    assert [hit.score is None for hit in explained] == [True, True, False]
    execute = backend._execute

    def before_the_write(index, spec):
        if spec.query is None:
            spec = replace(spec, filters=(*spec.filters, RugIndex.price > 10))
        return execute(index, spec)

    # 1 is written between the lookup and the vector search.
    monkeypatch.setattr(backend, "_execute", before_the_write)
    found = search.execute()
    assert [hit.id for hit in found] == ["7", "1", "0"]
    assert [hit.score is None for hit in found] == [True, True, False]


def test_a_live_meilisearch_limit_below_the_pins_is_refused(monkeypatch):
    index = ConformancePlaceIndex
    backend = MeilisearchBackend("meili", {})
    stored = [to_meili(index, index.prepare(row)) for row in PLACES]

    def answer(queries):
        return [
            {"hits": stored[:2], "totalHits": 2, "estimatedTotalHits": 2}
            for _ in queries
        ]

    monkeypatch.setattr(backend, "_multi", answer)
    monkeypatch.setattr(backend, "_hit_limit", lambda index: 2)
    near = index.embedding.nearest((1, 0, 0), k=1)
    search = index.search().query(sift.Pinned(("1", "2", "3"), near))
    with pytest.raises(sift.UnsupportedFeature, match="incomplete lookup"):
        backend.execute(index, search.spec)


def test_meilisearch_pins_a_vector_only_hybrid(monkeypatch):
    index = ConformancePlaceIndex
    backend = MeilisearchBackend("meili", {})
    stored = {str(row["id"]): to_meili(index, index.prepare(row)) for row in PLACES}
    asked: list[Any] = []

    def answer(queries):
        asked.extend(queries)
        responses = []
        for query in queries:
            keys = ["1", "4"] if "hybrid" in query else ["3"]
            hits = [{**stored[key], "_rankingScore": 0.9} for key in keys]
            responses.append(
                {"hits": hits, "totalHits": len(hits), "estimatedTotalHits": 4}
            )
        return responses

    monkeypatch.setattr(backend, "_multi", answer)
    monkeypatch.setattr(backend, "_hit_limit", lambda index: 1000)
    near = index.embedding.nearest((1, 0, 0), k=2)
    hybrid = index.search().hybrid("city", near, semantic_ratio=1).spec.query
    assert hybrid is not None
    search = (
        index.search()
        .query(sift.Pinned(("3",), hybrid))
        .filter(index.price < 180)
        .facet(index.kind.terms())
        .page(1, size=2)
    )
    found = backend.execute(index, search.spec)
    assert [hit.id for hit in found] == ["3", "1"]
    assert [hit.score for hit in found] == [None, 0.9]
    assert found.total == 3
    assert {bucket.value for bucket in found.facets[index.kind].buckets} == {
        "cabin",
        "cottage",
        "apartment",
    }
    # Neither request searches the text, and both are filtered.
    assert [query["q"] for query in asked] == ["", ""]
    assert all("price < 180" in query["filter"] for query in asked)
