"""Elasticsearch and OpenSearch run the shared suite plus these family tests."""

import asyncio
import datetime as dt
import os
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.esfamily import query as es
from python_sift.backends.esfamily.backend import ESFamilyBackend
from python_sift.backends.esfamily.mapping import MAX_KEYWORD_CHARACTERS, analysis_for
from python_sift.backends.opensearch import OpenSearchBackend
from python_sift.exceptions import BackendError, InvalidCursor
from python_sift.query.cursor import Snapshot
from python_sift.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


class ESFamilyConformance(BackendConformance):
    engine: str

    @pytest.fixture
    def alias(self, request) -> str:
        return request.getfixturevalue(f"{self.engine}_backend")

    def only_cabins(self, request: Any) -> Any:
        raise NotImplementedError

    def test_facet_values_page_past_false_word_boundaries(self, backend, loaded):
        class Labels(sift.Index):
            tags = sift.ListField(sift.KeywordField(), facetable=True)

            class Meta:
                name = "sift_word_boundaries"

        common = [f"aaa_zen{i}" for i in range(1001)]
        search = loaded.ensure(
            backend,
            Labels,
            [
                {
                    "id": 1,
                    "tags": [*common, "zenith", "Évora", "Kelvin", "İzmir", "ǅakovo"],
                },
                {"id": 2, "tags": common},
            ],
        )
        assert [b.value for b in search.facet_values(Labels.tags, "zen", size=1)] == [
            "zenith"
        ]
        assert [b.value for b in search.facet_values(Labels.tags, "év")] == ["Évora"]
        for prefix, expected in (("ke", "Kelvin"), ("i", "İzmir"), ("ǆa", "ǅakovo")):
            assert [b.value for b in search.facet_values(Labels.tags, prefix)] == [
                expected
            ]

    @pytest.mark.usefixtures("changes_places")
    def test_ids_over_512_bytes_are_refused_and_never_looked_up(
        self, backend, search
    ) -> None:
        index = ConformancePlaceIndex
        long_id = "x" * 513
        with pytest.raises(sift.DocumentError, match="512 bytes"):
            backend.upsert(index, [index.prepare({**MINIMAL, "id": long_id})])
        backend.delete(index, [long_id, "1"]).wait()
        assert sorted(hit.id for hit in search.execute()) == ["2", "3", "4"]

    @pytest.mark.usefixtures("changes_places")
    def test_keyword_values_too_long_to_index_are_kept_but_not_filterable(
        self, backend, search
    ) -> None:
        index = ConformancePlaceIndex
        huge = "x" * (MAX_KEYWORD_CHARACTERS + 1)
        backend.upsert(
            index, [index.prepare({**MINIMAL, "id": "9", "kind": huge})]
        ).wait()
        assert search.filter(index.kind == huge).execute().total == 0
        (hit,) = search.filter(sift.DocumentIds(("9",))).execute()
        assert hit.doc.kind == huge

    def test_native_hook_receives_the_dsl_search(self, search) -> None:
        results = search.native(self.only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert "hits" in results.raw

    @pytest.mark.usefixtures("changes_places")
    def test_selected_range_counts_follow_the_snapshot_cursor(self, backend, search):
        index = ConformancePlaceIndex
        prices = index.price.ranges([(None, 150), (150, None)], multi=True)
        paged = (
            search.facet(prices.select((150, None)))
            .order_by(index.price.asc())
            .snapshot()
            .page(1, size=1)
        )
        found = paged.execute()
        try:
            assert found.next_cursor
            backend.delete(index, ["3"]).wait()
            found = paged.after(found.next_cursor).execute()
            assert [hit.id for hit in found] == ["2"]
            assert [bucket.count for bucket in found.facets[index.price].buckets] == [
                2,
                2,
            ]
        finally:
            backend.close_snapshot(found.spec.snapshot)

    def test_closed_snapshot_cursor_is_refused(self, backend, search) -> None:
        paged = search.order_by(ConformancePlaceIndex.price.asc()).snapshot()
        first = paged.page(1, size=2).execute()
        assert first.spec.snapshot is not None
        backend.close_snapshot(first.spec.snapshot)
        with pytest.raises(InvalidCursor, match="expired"):
            paged.page(1, size=2).after(first.next_cursor).execute()

    def test_native_hooks_see_vector_queries(self, search) -> None:
        nearest = ConformancePlaceIndex.embedding.nearest((0, 1, 0), k=2)
        results = search.query(nearest).native(lambda request: request).execute()
        assert [hit.id for hit in results][0] == "3"

    @pytest.mark.usefixtures("changes_places")
    def test_rebuild_moves_the_alias_and_drops_the_old_index(self, backend) -> None:
        assert isinstance(backend, ESFamilyBackend)
        index = ConformancePlaceIndex
        alias = backend.alias_name(index)
        before = set(backend.alias_indices(alias))
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(MINIMAL)])
        rebuild.promote()
        after = set(backend.alias_indices(alias))
        assert len(after) == 1
        assert after.isdisjoint(before)
        assert all(not backend.alias_indices(name) for name in before)

    @pytest.mark.usefixtures("changes_places")
    def test_first_rebuild_creates_the_alias(self, backend) -> None:
        assert isinstance(backend, ESFamilyBackend)
        index = ConformancePlaceIndex
        for name in backend.alias_indices(backend.alias_name(index)):
            backend.client.indices.delete(index=name)
        rebuild = backend.start_rebuild(index)
        rebuild.upsert([index.prepare(MINIMAL)])
        rebuild.promote()
        assert len(backend.alias_indices(backend.alias_name(index))) == 1

    def test_function_score_reorders_by_a_field(self, search) -> None:
        index = ConformancePlaceIndex
        by_price = es.FunctionScore(
            sift.Match("sea"),
            functions=(es.field_value_factor(index.price),),
            boost_mode="replace",
        )
        assert [hit.id for hit in search.query(by_price).execute()] == ["2", "4", "1"]

    def test_decay_prefers_values_near_the_origin(self, search) -> None:
        index = ConformancePlaceIndex
        near_march = es.FunctionScore(
            None,
            functions=(
                es.decay(index.listed, origin=dt.date(2026, 3, 1), scale="10d"),
            ),
            boost_mode="replace",
        )
        assert [hit.id for hit in search.query(near_march).execute()][0] == "4"

    def test_raw_query_works_in_search_and_filter(self, search) -> None:
        raw = es.RawQuery({"match_phrase_prefix": {"title": "sea v"}})
        assert [hit.id for hit in search.query(raw).execute()] == ["4"]
        assert [hit.id for hit in search.filter(raw).execute()] == ["4"]

    def test_engine_nodes_combine_with_common_filters(self, search) -> None:
        index = ConformancePlaceIndex
        results = search.query(
            es.FunctionScore(
                sift.Match("sea"), functions=(es.field_value_factor(index.price),)
            )
        ).filter(index.kind == "apartment")
        assert sorted(hit.id for hit in results.execute()) == ["2", "4"]


class TestElasticsearchBackend(ESFamilyConformance):
    backend_path = "python_sift.backends.elasticsearch.ElasticsearchBackend"
    engine = "elasticsearch"

    def only_cabins(self, request: Any) -> Any:
        from elasticsearch.dsl import Q

        return request.filter(Q("term", kind="cabin"))


class TestOpenSearchBackend(ESFamilyConformance):
    backend_path = "python_sift.backends.opensearch.OpenSearchBackend"
    engine = "opensearch"

    def test_native_hybrid_keeps_one_order_across_multi_search_pages(self, search):
        near = ConformancePlaceIndex.embedding.nearest((0, 1, 0), k=4)
        ranked = search.hybrid("sea", near, semantic_ratio=0.7)
        expected = [hit.id for hit in ranked.execute()]
        multi = sift.MultiSearch((ranked,))
        assert [
            hit.id for number in (1, 2) for hit in multi.page(number, size=2).execute()
        ] == expected

    def test_hybrid_runs_as_an_opensearch_hybrid_query(self, search) -> None:
        index = ConformancePlaceIndex
        sent = []

        def capture(request):
            sent.append(request.to_dict())
            return request

        near_forest = index.embedding.nearest((0, 1, 0), k=4)
        results = (
            search.hybrid("sea", near_forest, semantic_ratio=0.7)
            .facet(index.kind.terms())
            .native(capture)
            .execute()
        )
        assert "hybrid" in sent[0]["query"]
        assert len(sent) == 1, "one request: no fusion by sift"
        assert sorted(hit.id for hit in results) == ["1", "2", "3", "4"]
        assert results.hits[0].id == "3", "mostly semantic: the forest first"
        assert {b.value for b in results.facets[index.kind].buckets} == {
            "apartment",
            "cottage",
            "cabin",
        }

    @pytest.fixture(autouse=True)
    def ml_on_data_nodes(self, backend) -> None:
        # A one-node test cluster has no ML nodes; let models run on it.
        if os.environ.get("SIFT_TEST_ENGINE_EMBEDDING"):
            backend.client.cluster.put_settings(
                body={
                    "persistent": {
                        "plugins.ml_commons.only_run_on_ml_node": False,
                        "plugins.ml_commons.native_memory_threshold": 100,
                        "plugins.ml_commons.jvm_heap_memory_threshold": 100,
                    }
                }
            )

    def only_cabins(self, request: Any) -> Any:
        from opensearchpy.helpers.query import Q

        return request.filter(Q("term", kind="cabin"))


MINIMAL: dict[str, object] = {
    "id": 1,
    "title": "t",
    "body": "b",
    "kind": "k",
    "amenities": [],
    "price": 1,
    "listed": dt.date(2026, 1, 1),
    "location": None,
    "embedding": (1.0, 0.0, 0.0),
}


ENGINES = {"elasticsearch": ElasticsearchBackend, "opensearch": OpenSearchBackend}


def mapping(index: type[sift.Index], family: str) -> dict[str, Any]:
    return ENGINES[family]("test", {}).mapping_for(index)


@pytest.mark.parametrize("family", ["elasticsearch", "opensearch"])
def test_mapping_follows_field_declarations(family: str) -> None:
    properties = mapping(ConformancePlaceIndex, family)["properties"]
    assert properties["title"] == {"type": "search_as_you_type"}  # autocomplete=True
    assert properties["body"] == {"type": "text"}
    # Longer keyword values are kept but not indexed: Lucene would refuse them.
    keyword = {"type": "keyword", "ignore_above": MAX_KEYWORD_CHARACTERS}
    assert properties["kind"] == keyword
    assert properties["amenities"] == keyword
    assert properties["price"] == {"type": "long"}
    assert properties["location"] == {"type": "geo_point"}
    assert properties["sift_id"] == {"type": "keyword"}  # the cursor tiebreak
    vector_type = "knn_vector" if family == "opensearch" else "dense_vector"
    assert properties["embedding"]["type"] == vector_type


def test_pinning_is_native_on_elasticsearch_and_emulated_on_opensearch() -> None:
    pinned = sift.Feature.RANKING_PINNED
    assert ElasticsearchBackend.features.support(pinned) is sift.Support.NATIVE
    assert OpenSearchBackend.features.support(pinned) is sift.Support.EMULATED


def _folding(family: str) -> Any:
    if family == "elasticsearch":
        from elasticsearch.dsl import analyzer
    else:
        from opensearchpy.helpers.analysis import analyzer
    return analyzer(
        "sift_folding", tokenizer="standard", filter=["lowercase", "asciifolding"]
    )


class CafeIndex(sift.Index):
    name = sift.TextField(
        options={
            "elasticsearch": {"analyzer": _folding("elasticsearch")},
            "opensearch": {"analyzer": _folding("opensearch")},
        }
    )

    class Meta:
        name = "sift_test_cafes"


@pytest.mark.parametrize("family", ["elasticsearch", "opensearch"])
def test_dsl_analyzers_define_their_own_settings(family: str) -> None:
    assert (
        mapping(CafeIndex, family)["properties"]["name"]["analyzer"] == "sift_folding"
    )
    assert analysis_for(CafeIndex, family)["analyzer"]["sift_folding"]["filter"] == [
        "lowercase",
        "asciifolding",
    ]


def test_two_analyzers_sharing_a_name_are_refused() -> None:
    from python_sift.exceptions import ConfigurationError
    from python_sift.text.analysis import PRESETS, Analyzer, Step

    class ClashIndex(sift.Index):
        title = sift.TextField(analyzer=PRESETS["names"])
        body = sift.TextField(analyzer=Analyzer("names", filters=(Step("lowercase"),)))

        class Meta:
            name = "sift_test_clash"

    with pytest.raises(ConfigurationError, match="two different analyzers"):
        analysis_for(ClashIndex, "elasticsearch")


class TestDSLAnalyzersOnTheEngine:
    @pytest.fixture(params=["elasticsearch", "opensearch"])
    def engine(self, request, search_backends):
        url = request.getfixturevalue(f"{request.param}_url")
        path = (
            "python_sift.backends.elasticsearch.ElasticsearchBackend"
            if request.param == "elasticsearch"
            else "python_sift.backends.opensearch.OpenSearchBackend"
        )
        search_backends["engine"] = {
            "BACKEND": path,
            "OPTIONS": {"hosts": [url], "index_prefix": "sift-test-"},
        }
        backends.close_all()
        backend = backends["engine"]
        rebuild = backend.start_rebuild(CafeIndex)
        rebuild.upsert([CafeIndex.prepare({"id": 1, "name": "Café Américain"})]).wait()
        rebuild.promote()
        yield backend
        backend.clear(CafeIndex).wait()

    def test_folding_matches_and_analyze_shows_it(self, engine) -> None:
        hits = CafeIndex.search("cafe americain").using("engine").execute()
        assert [hit.id for hit in hits] == ["1"]
        assert engine.analyze(CafeIndex, "name", "Café Américain") == [
            "cafe",
            "americain",
        ]


class StubEngine:
    """Sync and async client stubs of one engine, recording its open snapshots."""

    def __init__(self, family: str) -> None:
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.answer: Callable[[], dict[str, Any]] = found
        self.on_open: Callable[[], None] = lambda: None
        self.on_close: Callable[[], None] = lambda: None
        self.searching: asyncio.Event | None = None
        self.backend = ENGINES[family]("test", {})
        self.backend.clients = SimpleNamespace(  # ty: ignore[invalid-assignment]
            sync=SimpleNamespace(
                open_point_in_time=lambda **_: {"id": self.open()},
                create_pit=lambda **_: {"pit_id": self.open()},
                close_point_in_time=lambda id: self.close(id),
                delete_pit=lambda body: self.close(*body["pit_id"]),
                search=lambda body: self.respond(),
            ),
            asynchronous=SimpleNamespace(search=self.asearch),
        )

    def open(self) -> str:
        self.on_open()
        self.opened.append(f"pit-{len(self.opened)}")
        return self.opened[-1]

    def close(self, pit: str) -> None:
        self.on_close()
        self.closed.append(pit)

    def respond(self) -> Any:
        body = self.answer()
        if self.backend.family == "elasticsearch":
            return SimpleNamespace(body=body)
        return body

    async def asearch(self, body: dict[str, Any]) -> Any:
        if self.searching is not None:
            self.searching.set()
            await asyncio.Event().wait()
        return self.respond()

    def execute(self, mode: str, search: Any = None) -> Any:
        spec = (search or ConformancePlaceIndex.search().snapshot()).spec
        if mode == "sync":
            return self.backend._execute(ConformancePlaceIndex, spec)
        return asyncio.run(self.backend._aexecute(ConformancePlaceIndex, spec))

    def start(self) -> "asyncio.Task[Any]":
        spec = ConformancePlaceIndex.search().snapshot().spec
        return asyncio.create_task(self.backend._aexecute(ConformancePlaceIndex, spec))


def found(**extra: Any) -> dict[str, Any]:
    return {"hits": {"hits": [], "total": {"value": 0, "relation": "eq"}}, **extra}


def failing(error: Exception) -> Callable[..., Any]:
    def fail(*_: Any) -> Any:
        raise error

    return fail


@pytest.fixture(params=["elasticsearch", "opensearch"])
def stub(request) -> StubEngine:
    return StubEngine(request.param)


@pytest.mark.parametrize("mode", ["sync", "async"])
class TestSnapshotLifecycle:
    def test_success_leaves_the_latest_snapshot_open(self, stub, mode) -> None:
        stub.answer = lambda: found(pit_id="rotated")
        results = stub.execute(mode)
        assert results.spec.snapshot == Snapshot(60, "rotated")
        assert stub.opened == ["pit-0"] and stub.closed == []

    def test_transport_errors_close_it(self, stub, mode) -> None:
        stub.answer = failing(ConnectionError("down"))
        with pytest.raises(ConnectionError, match="down"):
            stub.execute(mode)
        assert stub.closed == ["pit-0"]

    def test_request_errors_close_it(self, stub, mode) -> None:
        hook = failing(ValueError("bad hook"))
        with pytest.raises(ValueError, match="bad hook"):
            stub.execute(mode, ConformancePlaceIndex.search().snapshot().native(hook))
        assert stub.closed == ["pit-0"]

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (found(pit_id="rotated", timed_out=True), BackendError),
            ({"pit_id": "rotated"}, KeyError),
        ],
    )
    def test_unusable_responses_close_the_rotated_id(
        self, stub, mode, response, error
    ) -> None:
        stub.answer = lambda: response
        with pytest.raises(error):
            stub.execute(mode)
        assert stub.closed == ["rotated"]

    def test_close_failures_keep_the_original_error(self, stub, mode) -> None:
        stub.answer = failing(ConnectionError("down"))
        stub.on_close = failing(RuntimeError("close refused"))
        with pytest.raises(ConnectionError, match="down") as caught:
            stub.execute(mode)
        assert "close refused" in caught.value.__notes__[0]

    def test_failing_to_open_closes_nothing(self, stub, mode) -> None:
        stub.on_open = failing(ConnectionError("down"))
        with pytest.raises(ConnectionError, match="down"):
            stub.execute(mode)
        assert stub.closed == []

    def test_a_cursors_snapshot_stays_open_for_a_retry(self, stub, mode) -> None:
        search = ConformancePlaceIndex.search()
        search = search._with(snapshot=Snapshot(60, "from-cursor"))
        stub.answer = failing(ConnectionError("down"))
        with pytest.raises(ConnectionError):
            stub.execute(mode, search)
        assert stub.opened == [] and stub.closed == []


def blocking_until(release: threading.Event) -> tuple[asyncio.Event, Any]:
    """An event set once the returned callback runs, in a worker thread, and
    that callback, which then waits for ``release``."""
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()

    def wait() -> None:
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)

    return entered, wait


async def cancel_twice(task: "asyncio.Task[Any]", release: threading.Event) -> None:
    for _ in range(2):
        task.cancel()
        await asyncio.sleep(0.01)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_cancelling_the_search_closes_its_snapshot(stub) -> None:
    async def check() -> None:
        stub.searching = asyncio.Event()
        task = stub.start()
        await asyncio.wait_for(stub.searching.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(check())
    assert stub.closed == ["pit-0"]


def test_cancelling_while_opening_closes_the_snapshot(stub) -> None:
    async def check() -> None:
        release = threading.Event()
        entered, stub.on_open = blocking_until(release)
        task = stub.start()
        await asyncio.wait_for(entered.wait(), 5)
        await cancel_twice(task, release)

    asyncio.run(check())
    assert stub.opened == stub.closed == ["pit-0"]


def test_cancelling_while_closing_finishes_closing(stub) -> None:
    async def check() -> None:
        release = threading.Event()
        stub.answer = failing(ConnectionError("down"))
        entered, stub.on_close = blocking_until(release)
        task = stub.start()
        await asyncio.wait_for(entered.wait(), 5)
        await cancel_twice(task, release)

    asyncio.run(check())
    assert stub.closed == ["pit-0"]


def test_loop_shutdown_while_opening_closes_the_snapshot(stub) -> None:
    release = threading.Event()
    tasks = []

    async def leave_searching() -> None:
        entered, stub.on_open = blocking_until(release)
        tasks.append(stub.start())
        await asyncio.wait_for(entered.wait(), 5)
        asyncio.get_running_loop().call_later(0.05, release.set)

    asyncio.run(leave_searching())
    assert tasks[0].cancelled()
    assert stub.opened == stub.closed == ["pit-0"]


def test_an_abandoned_search_raises_nothing(stub) -> None:
    async def check() -> None:
        stub.searching = asyncio.Event()
        spec = ConformancePlaceIndex.search().snapshot().spec
        searched = stub.backend._aexecute(ConformancePlaceIndex, spec)
        waiting = searched.send(None)
        await asyncio.wait([waiting])
        searched.close()

    asyncio.run(check())
