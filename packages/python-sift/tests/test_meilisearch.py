"""Meilisearch runs the shared suite plus its own mapping tests."""

import asyncio
import datetime as dt
from collections import Counter
from decimal import Decimal
from types import SimpleNamespace

import pytest
import requests
from meilisearch.errors import MeilisearchApiError

import python_sift as sift
from python_sift import configuration, indexing
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.backends.meilisearch.compiler import FilterCompiler
from python_sift.backends.meilisearch.schema import settings_for, to_meili
from python_sift.backends.meilisearch.values import MAX_FILTER_BYTES
from python_sift.configuration import FieldSettings, IndexSettings
from python_sift.exceptions import (
    BackendError,
    ConfigurationError,
    DocumentError,
    UnsupportedFeature,
)
from python_sift.query import cursor, stopwords
from python_sift.schema import popularity
from python_sift.testing import (
    PLACES,
    TRICKY,
    BackendConformance,
    ConformancePlaceIndex,
    ConformanceTrickyIndex,
)
from python_sift.testing.base import aids, ids
from python_sift.testing.ranking import GOODS, Goods


class Option(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True, null=True)
    size = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, facetable=True, null=True)
    from_day = sift.DateField(filterable=True, null=True)
    note = sift.TextField(null=True)


class ShirtIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(filterable=True, facetable=True)
    rank = sift.IntegerField(filterable=True, sortable=True)
    options = sift.NestedField(Option)

    class Meta:
        name = "sift_meili_shirts"


def shirt(key, brand, options):
    return {
        "id": key,
        "title": "Linen shirt",
        "brand": brand,
        "rank": int(key),
        "options": [
            {"color": color, "size": size, "price": price, "from_day": day}
            for color, size, price, day in options
        ],
    }


DAY = dt.date(2027, 1, 2)
SHIRTS = [
    shirt("1", "acme", [("red", "M", 10, None), ("blue", "S", 20, None)]),
    # Red and M, on different elements.
    shirt("2", "acme", [("red", "S", 10, None), ("blue", "M", 20, None)]),
    # Red and M on the last of more elements than any other shirt has.
    shirt("3", "zeta", [("blue", "S", 20, None)] * 11 + [("red", "M", 30, DAY)]),
    shirt("4", "zeta", []),
    shirt("5", "acme", [(None, "M", None, None)]),
]


def compiled(node, most):
    return FilterCompiler(ShirtIndex, "meili", {"options": most}).compile(node)


def test_elements_are_stored_by_position_with_only_what_filters_read():
    elements = [("red", "M", 10, DAY), (None, "M", 10, DAY)]
    doc = ShirtIndex.prepare(shirt("1", "acme", elements))
    stored = to_meili(ShirtIndex, doc)
    seconds = (DAY - dt.date(1970, 1, 1)).days * 86400
    assert stored["sift_c_options"] == 2
    assert stored["sift_v_options"] == ["1:color", "1:size", "1:price", "1:from_5fday"]
    assert stored["sift_e_options"] == {
        "color": {"0": "red"},
        "size": {"0": "M", "1": "M"},
        "price": {"0": 10.0, "1": 10.0},
        "from_day": {"0": seconds, "1": seconds},
    }
    filterable = settings_for(ShirtIndex, [])["filterableAttributes"]
    assert {
        "sift_c_options",
        "sift_v_options",
        "sift_e_options.color",
    } <= set(filterable)
    assert "sift_e_options.note" not in filterable


def test_match_filters_every_position_on_its_own():
    options = ShirtIndex.options
    red_medium = options.match((options.color == "red") & ~(options.size == "M"))
    assert compiled(red_medium, 2) == " OR ".join(
        f"(sift_c_options > {n} AND "
        f'((sift_e_options.color.{n} = "red") AND '
        f'(NOT (sift_e_options.size.{n} = "M"))))'
        for n in (0, 1)
    )
    # No document has an element: nothing matches, and its negation is everything.
    assert compiled(red_medium, 0) == "sift_key NOT EXISTS"
    assert compiled(~red_medium, 0) == "NOT (sift_key NOT EXISTS)"


def test_match_compares_dates_and_decimals_as_numbers():
    options = ShirtIndex.options
    dated = options.match(options.from_day.exists() & (options.price <= Decimal(15)))
    assert compiled(dated, 1) == (
        "(sift_c_options > 0 AND ((NOT (sift_e_options.from_day.0 NOT EXISTS "
        "OR sift_e_options.from_day.0 IS NULL OR sift_e_options.from_day.0 IS EMPTY)) "
        'AND (sift_e_options.price.0 <= "15.0")))'
    )


def test_a_match_asks_how_many_elements_there_are_first(monkeypatch):
    backend = MeilisearchBackend("meili", {})
    sent = []

    def answer(queries):
        sent.append(queries)
        if queries[0].get("facets") == ["sift_c_options"]:
            stats = {"sift_c_options": {"min": 0, "max": 3}}
            return [{"facetStats": stats}, {"totalHits": 0}]
        return [{"hits": [], "totalHits": 0} for _ in queries]

    monkeypatch.setattr(backend, "_multi", answer)
    options = ShirtIndex.options
    matching = ShirtIndex.search().filter(options.match(options.color == "red"))
    backend.execute(ShirtIndex, matching.spec)
    (counting, uncovered), (main,) = sent
    assert counting["facets"] == ["sift_c_options"]
    assert counting["hitsPerPage"] == 0 and "filter" not in counting
    # Only what this match() reads has to be there.
    assert uncovered["filter"] == 'NOT ((sift_v_options = "1:color"))'
    assert main["filter"].count("sift_c_options >") == 3
    # The second copy of the elements isn't sent back with the hits.
    assert "options" in main["attributesToRetrieve"]
    assert "sift_e_options" not in main["attributesToRetrieve"]
    # The number can grow with any write, so it's asked again.
    backend.execute(ShirtIndex, matching.spec)
    assert len(sent) == 4
    # Searches without match() don't pay for it.
    backend.execute(ShirtIndex, ShirtIndex.search().spec)
    assert len(sent) == 5
    assert backend.features.support(Feature.FILTER_NESTED) is Support.EMULATED


@pytest.fixture
def configured():
    """Applies field settings to ShirtIndex, as an admin's would be."""
    previous = configuration.provider

    def apply(**fields):
        settings = IndexSettings(fields=fields)
        configuration.use(lambda index: settings if index is ShirtIndex else None)

    yield apply
    configuration.use(previous)


def test_configuration_decides_which_sub_fields_match(configured):
    configured(
        **{
            "options.note": FieldSettings(filterable=True),
            "options.price": FieldSettings(filterable=False, facetable=False),
        }
    )
    row = shirt("1", "acme", [("red", "M", 10, DAY)])
    row["options"][0]["note"] = "Slim fit"
    stored = to_meili(ShirtIndex, ShirtIndex.prepare(row))
    assert stored["sift_e_options"]["note"] == {"0": "Slim fit"}
    assert "price" not in stored["sift_e_options"]
    filterable = settings_for(ShirtIndex, [])["filterableAttributes"]
    assert "sift_e_options.note" in filterable
    assert "sift_e_options.price" not in filterable


@pytest.mark.parametrize("name", ["sift_c_parts", "sift_e_parts", "sift_v_parts"])
def test_a_field_named_like_the_stored_elements_is_refused(name):
    attrs = {
        "parts": sift.NestedField(Option),
        name: sift.KeywordField(),
        "Meta": type("Meta", (), {"name": f"clash_{name}"}),
    }
    clashing = type("ClashingIndex", (sift.Index,), attrs)
    with pytest.raises(ConfigurationError, match=name):
        settings_for(clashing, [])


def test_a_match_too_long_to_send_is_refused_before_its_built(monkeypatch):
    options = ShirtIndex.options
    many = options.match(options.size.any_of([f"size {n}" for n in range(1000)]))
    assert len(compiled(many, 10)) < MAX_FILTER_BYTES
    built = []
    build = FilterCompiler._at
    monkeypatch.setattr(
        FilterCompiler,
        "_at",
        lambda self, node, at: built.append(at) or build(self, node, at),
    )
    with pytest.raises(UnsupportedFeature, match="60,000 elements"):
        compiled(many, 60_000)
    assert built == [59_999]
    # Together, too: each of these fits on its own.
    compiled(many, 25)
    with pytest.raises(UnsupportedFeature):
        compiled(many & options.match(options.size == "M") & many, 25)


def engine(monkeypatch, backend, *, uncovered=0, documents=3, refuses=False):
    """Answers for an existing index: how many documents lack positions, or
    that it can't filter by them."""

    def answer(queries):
        if refuses:
            message = "Attribute `sift_v_options` is not filterable."
            raise BackendError(f"Meilisearch: {message}")
        return [{"hits": [], "totalHits": uncovered} for _ in queries]

    live = SimpleNamespace(
        get_stats=lambda: SimpleNamespace(number_of_documents=documents),
        get_pagination_settings=lambda: SimpleNamespace(max_total_hits=1000),
    )
    client = SimpleNamespace(get_raw_index=lambda uid: {}, index=lambda uid: live)
    updated = []
    monkeypatch.setattr(backend, "_multi", answer)
    monkeypatch.setattr(backend, "_client", client)
    monkeypatch.setattr(backend, "create_index", lambda index, uid: updated.append(uid))
    return updated


WILDCARD = {"OPTIONS": {"index_settings": {"filterableAttributes": ["*"]}}}


@pytest.mark.parametrize("options", [{}, WILDCARD])
def test_documents_without_their_positions_are_noticed(monkeypatch, options):
    backend = MeilisearchBackend("meili", options)
    updated = engine(monkeypatch, backend, uncovered=1)
    with pytest.raises(ConfigurationError, match="sift rebuild"):
        backend.setup(ShirtIndex)
    assert not updated
    # In a search too, rather than finding too little or, negated, too much.
    matching = ShirtIndex.search().exclude(red_medium())
    with pytest.raises(ConfigurationError, match="sift rebuild"):
        backend.execute(ShirtIndex, matching.spec)
    # Neither searches nor indexes without match() are held up.
    backend.execute(ShirtIndex, ShirtIndex.search().spec)
    backend.setup(ConformancePlaceIndex)
    assert updated == ["sift_conformance_places"]
    updated = engine(monkeypatch, backend, uncovered=0)
    backend.setup(ShirtIndex)
    assert updated == ["sift_meili_shirts"]


def test_setup_of_an_index_from_before_positions_were_filterable(monkeypatch):
    backend = MeilisearchBackend("meili", {})
    engine(monkeypatch, backend, refuses=True)
    with pytest.raises(ConfigurationError, match="sift rebuild"):
        backend.setup(ShirtIndex)
    updated = engine(monkeypatch, backend, refuses=True, documents=0)
    backend.setup(ShirtIndex)
    assert updated == ["sift_meili_shirts"]
    # Own settings that leave the positions out only rule out match().
    own = {"index_settings": {"filterableAttributes": ["brand"]}}
    backend = MeilisearchBackend("meili", {"OPTIONS": own})
    updated = engine(monkeypatch, backend, refuses=True)
    backend.setup(ShirtIndex)
    assert updated == ["sift_meili_shirts"]


class FakeServer:
    """The tasks of a rebuild: each write succeeds, or fails when told to."""

    def __init__(self):
        self.tasks = {}
        self.indexes = {"sift_meili_shirts"}
        self.failing = False
        self.swapped = False

    def _task(self, status="succeeded"):
        uid = len(self.tasks) + 1
        error = {"message": "too many attributes"} if status == "failed" else None
        task = SimpleNamespace(uid=uid, task_uid=uid, status=status, error=error)
        self.tasks[uid] = task
        return task

    def get_raw_index(self, uid):
        if uid not in self.indexes:
            raise MeilisearchApiError("", missing_index())
        return {}

    def create_index(self, uid, options):
        self.indexes.add(uid)
        return self._task()

    def delete_index(self, uid):
        self.indexes.remove(uid)
        return self._task()

    def swap_indexes(self, pairs):
        self.swapped = True
        return self._task()

    def index(self, uid):
        return SimpleNamespace(
            update_settings=lambda settings: self._task(),
            add_documents=lambda docs, primary_key: self._task(
                "failed" if self.failing else "succeeded"
            ),
        )

    def wait_for_task(self, uid, timeout_in_ms):
        return self.tasks[uid]

    def get_tasks(self, parameters):
        failed = [t for t in self.tasks.values() if t.status == "failed"]
        return SimpleNamespace(results=failed[::-1][:1])


def missing_index():
    response = requests.Response()
    response.status_code = 404
    response._content = b'{"message": "not found", "code": "index_not_found"}'
    return response


@pytest.fixture
def server(search_backends, monkeypatch):
    search_backends["meili"] = {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend"
    }
    backend = backends["meili"]
    fake = FakeServer()
    monkeypatch.setattr(backend, "_client", fake)
    monkeypatch.setattr(backend, "_ranking_rules", [])
    return fake


def test_a_rebuild_with_a_failed_write_leaves_the_live_index(server):
    server._task("failed")  # an earlier rebuild's, under the same name
    indexing.rebuild(ShirtIndex, SHIRTS, using=["meili"])
    assert server.swapped
    server.swapped, server.failing = False, True
    with pytest.raises(BackendError, match="too many attributes"):
        indexing.rebuild(ShirtIndex, SHIRTS, using=["meili"])
    assert not server.swapped
    assert server.indexes == {"sift_meili_shirts"}
    assert backends["meili"].rebuilding(ShirtIndex) is None
    # So the next one can start.
    server.failing = False
    asyncio.run(indexing.arebuild(ShirtIndex, SHIRTS, using=["meili"]))
    assert server.swapped


def test_a_write_from_elsewhere_that_failed_stops_a_rebuild_too(server):
    rebuild = backends["meili"].start_rebuild(ShirtIndex)
    rebuild.upsert(ShirtIndex.prepare_many(SHIRTS))
    server._task("failed")
    with pytest.raises(BackendError, match="too many attributes"):
        rebuild.promote()
    assert not server.swapped


def test_a_document_with_more_elements_than_the_index_can_hold_is_refused():
    backend = MeilisearchBackend("meili", {})
    backend.check_document(ShirtIndex, ShirtIndex.prepare(SHIRTS[2]))
    huge = shirt("1", "acme", [("red", "M", 1, None)] * 20_000)
    doc = ShirtIndex.prepare(huge)
    with pytest.raises(DocumentError, match="nested elements"):
        backend.check_document(ShirtIndex, doc)


def test_a_range_is_met_by_one_value():
    # As two comparisons, prices of 10 and 20 would each meet one.
    price = ShirtIndex.options.price
    between = FilterCompiler(ShirtIndex, "meili").compile(
        price.range(Decimal(12), Decimal(18))
    )
    assert between == 'sift_n_options.price "12.0" TO "18.0"'


class LiveIndex:
    """An index of shirts by brand, with limits of its own: a facet keeps its
    first values by name, and totals stop at the most hits it counts."""

    def __init__(self, brands, *, max_values, max_hits=1000):
        self.brands = list(brands)
        self.max_values = max_values
        self.max_hits = max_hits
        self.asked = []
        self.written_after_counting = []

    def index(self, uid):
        return self

    def get_faceting_settings(self):
        self.asked.append("faceting")
        return SimpleNamespace(max_values_per_facet=self.max_values)

    def get_pagination_settings(self):
        self.asked.append("pagination")
        return SimpleNamespace(max_total_hits=self.max_hits)

    def answer(self, queries):
        return [self._answer(query) for query in queries]

    def _answer(self, query):
        counting = "facets" in query
        self.asked.append("counts" if counting else "documents")
        brands = Counter(self.brands)
        hits = [
            {"sift_id": str(n), "sift_key": str(n), "brand": brand}
            for n, brand in enumerate(self.brands)
        ]
        response = {
            "hits": hits[: min(query["hitsPerPage"], self.max_hits)],
            "totalHits": min(len(hits), self.max_hits),
            "facetDistribution": {
                "brand": {b: brands[b] for b in sorted(brands)[: self.max_values]}
            },
        }
        if counting and self.written_after_counting:
            self.brands.append(self.written_after_counting.pop())
        return response


BRANDS = ["acme", "bolt", "core", "zeta", "zeta", "zinc"]


@pytest.fixture
def live(monkeypatch):
    def connect(options=None, *, brands=BRANDS, **limits):
        backend = MeilisearchBackend("meili", {"OPTIONS": options or {}})
        index = LiveIndex(brands, **limits)
        monkeypatch.setattr(backend, "_client", index)
        monkeypatch.setattr(backend, "_multi", index.answer)

        async def answer(queries):
            return index.answer(queries)

        monkeypatch.setattr(backend, "_amulti", answer)
        return backend, index

    return connect


@pytest.mark.parametrize(
    ("stored", "selected"),
    [("Acme", "acme"), (" café ", "CAFE\u0301"), ("a" * 469, "a" * 468 + "b")],
)
def test_selected_spellings_share_the_engines_facet_count(live, stored, selected):
    backend, index = live(brands=[stored] * 2, max_values=20)
    spec = ShirtIndex.search().facet(ShirtIndex.brand.terms().select(selected)).spec
    found = backend.execute(ShirtIndex, spec)
    assert found.facets["brand"].buckets == (sift.Bucket(selected, 2, True),)
    assert found.raw["facetDistribution"]["brand"] == {stored: 2}
    assert index.asked == ["counts"]


def test_index_settings_decide_the_limits(monkeypatch):
    own = {
        "pagination": {"maxTotalHits": 5000},
        "faceting": {"maxValuesPerFacet": 300, "sortFacetValuesBy": {"*": "count"}},
    }
    options = {"max_total_hits": 20, "max_values_per_facet": 10, "index_settings": own}
    backend = MeilisearchBackend("meili", {"OPTIONS": options})
    assert backend.features.limits.max_total_hits == backend.max_total_hits == 5000
    assert backend.max_values_per_facet == 300
    sent = []
    server = FakeServer()
    applied = SimpleNamespace(
        update_settings=lambda settings: sent.append(settings) or server._task()
    )
    monkeypatch.setattr(server, "index", lambda uid: applied)
    monkeypatch.setattr(backend, "_client", server)
    monkeypatch.setattr(backend, "_ranking_rules", [])
    backend.create_index(ShirtIndex, "sift_meili_shirts")
    assert {name: sent[0][name] for name in own} == own


def red_medium():
    options = ShirtIndex.options
    return options.match((options.color == "red") & (options.size == "M"))


@pytest.mark.containers
class TestMatchingOneElement:
    @pytest.fixture
    def shirts(self, meilisearch_backend):
        backend = backends[meilisearch_backend]
        assert isinstance(backend, MeilisearchBackend)
        if backend.index_exists(backend.index_uid(ShirtIndex)):
            backend.clear(ShirtIndex).wait()
        backend.setup(ShirtIndex)
        backend.upsert(ShirtIndex, ShirtIndex.prepare_many(SHIRTS)).wait()
        return ShirtIndex.search().using(meilisearch_backend)

    @staticmethod
    def found(search):
        return sorted(hit.id for hit in search.execute())

    def test_conditions_hold_for_one_element_at_any_position(self, shirts) -> None:
        options = ShirtIndex.options
        assert self.found(shirts.filter(red_medium())) == ["1", "3"]
        assert self.found(shirts.exclude(red_medium())) == ["2", "4", "5"]
        not_medium = options.match((options.color == "red") & ~(options.size == "M"))
        assert self.found(shirts.filter(not_medium)) == ["2"]
        # An element without a colour isn't red; a shirt without elements has none.
        not_red = options.match(options.color != "red")
        assert self.found(shirts.filter(not_red)) == ["1", "2", "3", "5"]
        dated = options.match(options.from_day.exists() & (options.price > Decimal(20)))
        assert self.found(shirts.filter(dated)) == ["3"]
        assert self.found(shirts.filter(red_medium() | (ShirtIndex.rank == 4))) == [
            "1",
            "3",
            "4",
        ]

    async def _all(self, search):
        return sorted(hit.id for hit in await search.aexecute())

    def test_matching_elements_and_nested_counts_share_string_identity(self, shirts):
        options = ShirtIndex.options
        backend = shirts.get_backend()
        extra = shirt("6", "acme", [("Red", "m", 10, None), ("RED", "M", 20, None)])
        backend.upsert(ShirtIndex, [ShirtIndex.prepare(extra)]).wait()
        picked = shirts.pick_within(options).facet(
            options.color.terms(multi=True).select("RED"),
            options.size.terms(multi=True).select("m"),
        )
        found = asyncio.run(picked.aexecute())
        assert {item.id: len(item.matched["options"]) for item in found} == {
            "1": 1,
            "3": 1,
            "6": 2,
        }
        assert found.facets[options.color].buckets[0] == sift.Bucket("RED", 3, True)
        assert found.facets[options.size].buckets[0] == sift.Bucket("m", 3, True)
        assert [b.count for b in picked.facet_values(options.color, "re")] == [3]
        direct = shirts.filter(options.match(options.color == "RED")).execute()
        assert all(item.matched["options"] for item in direct)

    def test_async_searches_match_too(self, shirts) -> None:
        assert asyncio.run(self._all(shirts.filter(red_medium()))) == ["1", "3"]

    def test_a_longer_document_is_matched_as_soon_as_its_written(self, shirts) -> None:
        assert self.found(shirts.filter(red_medium())) == ["1", "3"]
        many = [("blue", "S", 20, None)] * 40 + [("red", "M", 30, None)]
        backend = shirts.get_backend()
        longer = ShirtIndex.prepare_many([shirt("6", "acme", many)])
        backend.upsert(ShirtIndex, longer).wait()
        assert self.found(shirts.filter(red_medium())) == ["1", "3", "6"]

    def test_a_document_without_its_positions_is_noticed(self, shirts) -> None:
        backend = shirts.get_backend()
        old = to_meili(ShirtIndex, ShirtIndex.prepare(SHIRTS[0])) | {"sift_key": "old"}
        live = backend.client.index(backend.index_uid(ShirtIndex))
        for covered in (None, ["1:color"]):
            old["sift_v_options"] = covered
            backend.wait(live.add_documents([old]))
            with pytest.raises(ConfigurationError, match="sift rebuild"):
                shirts.filter(red_medium()).execute()
            with pytest.raises(ConfigurationError, match="sift rebuild"):
                backend.setup(ShirtIndex)
        # It has the colours, so what only reads those can be answered.
        options = ShirtIndex.options
        blue = shirts.filter(options.match(options.color == "blue")).execute()
        assert blue.total == 4

    def test_a_failed_write_keeps_a_rebuild_from_going_live(self, shirts) -> None:
        backend = shirts.get_backend()
        rebuild = backend.start_rebuild(ShirtIndex, force=True)
        rebuild.upsert(ShirtIndex.prepare_many(SHIRTS[:1]))
        # Meilisearch refuses a document without its key.
        backend.client.index(rebuild.target).add_documents([{"title": "No key"}])
        with pytest.raises(BackendError):
            rebuild.promote()
        assert self.found(shirts) == ["1", "2", "3", "4", "5"]
        assert not backend.index_exists(rebuild.target)
        backend.start_rebuild(ShirtIndex).abort()

    def test_totals_facets_and_pages_count_the_matches(self, shirts) -> None:
        brand, rank = ShirtIndex.brand, ShirtIndex.rank
        matching = shirts.query("linen").filter(red_medium())
        picked = matching.facet(brand.terms(multi=True).select("acme")).execute()
        assert [hit.id for hit in picked] == ["1"]
        assert picked.total == 1
        assert {b.value: b.count for b in picked.facets[brand].buckets} == {
            "acme": 1,
            "zeta": 1,
        }
        ordered = matching.order_by(rank.asc())
        first = ordered.page(1, size=1).execute()
        assert ([hit.id for hit in first], first.total) == (["1"], 2)
        assert [hit.id for hit in ordered.page(2, size=1).execute()] == ["3"]
        after = ordered.page(1, size=1).after(first.next_cursor).execute()
        assert ([hit.id for hit in after], after.total) == (["3"], 2)
        assert [(b.value, b.count) for b in matching.facet_values(brand, "z")] == [
            ("zeta", 1)
        ]

    def test_one_nested_value_must_meet_both_bucket_edges(self, shirts):
        price = ShirtIndex.options.price
        ranges = price.ranges([(None, 10), (10, 15), (15, 20), (20, 30), (30, None)])
        found = shirts.facet(ranges).execute()
        assert [b.count for b in found.facets[price].buckets] == [0, 2, 0, 3, 1]
        found = shirts.facet(price.histogram(interval=5)).execute()
        assert [(b.value, b.count) for b in found.facets[price].buckets] == [
            (10, 2),
            (20, 3),
            (30, 1),
        ]
        any_price = shirts.facet(price.ranges([(None, None)])).execute()
        assert any_price.facets[price].buckets[0].count == 3

    def test_selected_brand_keeps_the_count_of_merged_spellings(self, shirts):
        backend = shirts.get_backend()
        rows = [shirt("1", "Acme", []), shirt("2", "acme", [])]
        backend.upsert(ShirtIndex, ShirtIndex.prepare_many(rows)).wait()
        search = shirts.filter(ShirtIndex.rank <= 2).cache(False)
        brand = ShirtIndex.brand.terms(multi=True)
        distribution = search.facet(brand).execute().raw["facetDistribution"]["brand"]
        (spelling,) = distribution
        assert distribution[spelling] == 2
        selected = "acme" if spelling == "Acme" else "Acme"
        picked = search.facet(brand.select(selected))
        for found in (picked.execute(), asyncio.run(picked.aexecute())):
            assert found.total == 2
            assert found.facets["brand"].buckets == (sift.Bucket(selected, 2, True),)
            assert found.raw[1]["facetDistribution"]["brand"] == distribution

    def test_pinned_documents_have_to_match_too(self, shirts) -> None:
        pinned = shirts.query(sift.Pinned(("2", "3"), sift.Match("linen")))
        results = pinned.filter(red_medium()).execute()
        assert [hit.id for hit in results] == ["3", "1"]
        assert results.total == 2
        assert [len(hit.matched["options"]) for hit in results] == [1, 1]

    def test_a_range_is_met_by_one_value(self, shirts) -> None:
        price = ShirtIndex.options.price
        assert self.found(shirts.filter(price.range(Decimal(12), Decimal(18)))) == []
        assert self.found(shirts.filter(price.range(Decimal(20), Decimal(25)))) == [
            "1",
            "2",
            "3",
        ]


@pytest.mark.containers
class TestMeilisearchBackend(BackendConformance):
    @pytest.fixture
    def alias(self, meilisearch_backend: str) -> str:
        return meilisearch_backend

    def test_sparse_hybrid_keeps_only_matching_unembedded_documents(
        self, backend, loaded
    ):
        class Images(sift.Index):
            title = sift.TextField()
            embedding = sift.VectorField(dims=3, null=True)

            class Meta:
                name = "sift_sparse_hybrid"

        search = loaded.ensure(
            backend,
            Images,
            [
                {"id": 1, "title": "first", "embedding": (1, 0, 0)},
                {"id": 2, "title": "missing", "embedding": None},
                {"id": 3, "title": "other", "embedding": None},
            ],
        )
        near = Images.embedding.nearest((1, 0, 0), k=5)
        semantic = search.hybrid("absent", near, semantic_ratio=1).execute()
        assert [hit.id for hit in semantic] == ["1"]
        mixed = search.hybrid("missing", near).execute()
        assert sorted(hit.id for hit in mixed) == ["1", "2"]
        backend.setup(Images)
        live = backend.client.index(backend.index_uid(Images))
        legacy = {"sift_key": "legacy", "_vectors": {"sift_embedding": None}}
        backend.wait(live.add_documents([legacy]))
        with pytest.raises(ConfigurationError, match="sift rebuild"):
            backend.setup(Images)
        backend.wait(live.update_filterable_attributes(["sift_key"]))
        with pytest.raises(ConfigurationError, match="sift rebuild"):
            backend.setup(Images)

    def test_nearest_facets_fetch_full_documents_only_for_the_page(
        self, search, backend, monkeypatch
    ):
        index = ConformancePlaceIndex
        ranked = search.query(index.embedding.nearest((1, 0, 0), k=4))
        expected = (
            ranked.filter(index.kind == "apartment").page(2, size=1).execute().hits[0]
        )
        sent = []
        multi = backend._multi

        def capture(queries):
            sent.extend(queries)
            return multi(queries)

        monkeypatch.setattr(backend, "_multi", capture)
        result = (
            ranked.facet(
                index.kind.terms(multi=True).select("apartment"), index.price.stats()
            )
            .page(2, size=1)
            .execute()
        )
        assert list(result.facets) == ["kind", "price"]
        assert result.hits[0].id == expected.id
        assert result.hits[0].score == expected.score
        assert result.hits[0].doc.embedding == expected.doc.embedding
        assert [
            q["hitsPerPage"]
            for q in sent
            if q.get("hitsPerPage", q.get("limit"))
            and "embedding" in q.get("attributesToRetrieve", ["embedding"])
        ] == [1]

    def test_counts_go_past_every_limit_of_the_engine(self, search, backend):
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        limits = backend.values_listed
        backend.wait(live.update_pagination_settings({"maxTotalHits": 2}))
        backend.wait(live.update_faceting_settings({"maxValuesPerFacet": 1}))
        backend.values_listed = 1
        try:
            faceted = search.facet(
                index.kind.terms().select("cabin"),
                index.price.ranges([(None, 500)], stats=True),
            )
            for found in (
                search.page(1, size=1).cache(False).execute(),
                asyncio.run(search.page(1, size=1).cache(False).aexecute()),
            ):
                assert found.total == 4 and found.total_is_exact
            everything = search.facet(index.price.ranges([(None, 500)])).cache(False)
            (bucket,) = everything.execute().facets[index.price].buckets
            assert bucket.count == 4
            rare = search.facet(index.kind.terms(multi=True).select("cabin"))
            picked = rare.cache(False).execute()
            assert picked.total == 1
            assert sift.Bucket("cabin", 1, True) in picked.facets[index.kind].buckets
            assert faceted.cache(False).execute().total == 1
            values = search.cache(False).facet_values(index.kind, "cab")
            assert values == [sift.Bucket("cabin", 1)]
        finally:
            backend.values_listed = limits
            backend.setup(index)

    def test_hierarchy_uses_the_server_limit_at_search_time(self, backend, loaded):
        class Shop(sift.Index):
            categories = sift.HierarchyField()

            class Meta:
                name = "sift_capped_categories"

        search = loaded.ensure(backend, Shop, [{"id": 1, "categories": "Home/Office"}])
        facet = Shop.categories
        ranked = search.facet(facet.hierarchy()).cache(False)
        live = backend.client.index(backend.index_uid(Shop))
        backend.wait(live.update_faceting_settings({"maxValuesPerFacet": 1}))
        try:
            short = ranked.execute(), asyncio.run(ranked.aexecute())
        finally:
            backend.setup(Shop)
        for result in short:
            with pytest.raises(UnsupportedFeature, match="complete hierarchy"):
                facet.tree(result)
        assert facet.tree(ranked.execute())[0].children[0].path == "Home/Office"

    def test_native_hook_receives_the_query_parameters(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter": 'kind = "cabin"'}

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]

    def test_native_filters_apply_to_separate_counts_and_pins(self, search):
        index = ConformancePlaceIndex

        def restrict(query):
            query["filter"] = [
                part for part in (query.get("filter"), "price < 150") if part
            ]

        limited = search.native(restrict)
        found = limited.facet(
            index.kind.terms(multi=True).select("cabin"),
            index.price.ranges([(None, 100), (100, None)], stats=True),
        ).execute()
        assert [h.id for h in found] == ["3"]
        assert {b.value for b in found.facets[index.kind].buckets} == {
            "cottage",
            "cabin",
        }
        assert found.facets[index.price].stats == sift.Stats(90, 90)
        assert [b.count for b in found.facets[index.price].buckets] == [1, 0]
        pinned = limited.query(sift.Pinned(("2", "3"), sift.Everything())).execute()
        assert [h.id for h in pinned] == ["3", "1"]
        assert pinned.total == 2
        ordered = limited.order_by(index.price.asc()).page(1, size=1)
        first = ordered.execute()
        second = ordered.after(first.next_cursor).execute()
        assert [h.id for h in second] == ["1"]
        assert second.total == 2

    def test_native_hooks_narrow_facet_value_searches_too(self, search) -> None:
        def only_cabins(params):
            return {**params, "filter": 'kind = "cabin"'}

        kind = ConformancePlaceIndex.kind
        hooked = search.native(only_cabins)
        assert [(b.value, b.count) for b in hooked.facet_values(kind, "c")] == [
            ("cabin", 1)
        ]
        assert hooked.facet_values(kind, "ap") == []

    def test_relevance_can_only_follow_a_sort(self, search) -> None:
        index = ConformancePlaceIndex
        ordered = search.query("sea").order_by(index.price.asc())
        assert [hit.id for hit in ordered.execute()] == ["1", "4", "2"]
        with pytest.raises(UnsupportedFeature):
            search.query("sea").order_by(sift.score.desc(), index.price.asc()).execute()

    def test_pinned_documents_lead_the_first_page_only(self, search) -> None:
        pinned = search.query(sift.Pinned(("3", "2"), sift.Match("sea")))
        first = [hit.id for hit in pinned.page(1, size=3).execute()]
        second = pinned.page(2, size=3).execute()
        assert first[:2] == ["3", "2"]
        assert len(first) + len(second.hits) == 4 and second.total == 4

    def test_pinned_documents_lead_sorted_hits(self, search) -> None:
        index = ConformancePlaceIndex
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        ordered = pinned.order_by(index.price.asc()).execute()
        assert [hit.id for hit in ordered] == ["2", "3", "1", "4"]

    @pytest.mark.parametrize("pins", [("4",), ("4", "2")])
    def test_pins_lead_their_group_only_once(self, search, pins):
        index = ConformancePlaceIndex
        ranked = (
            search.query(sift.Pinned(pins, sift.Everything()))
            .order_by(index.price.desc())
            .collapse(index.kind)
            .facet(index.kind.terms())
            .only(index.title)
        )
        found = ranked.execute()
        assert [hit.id for hit in found] == ["4", "1", "3"]
        assert found.total == 3
        assert all(hit.doc.kind is None for hit in found)
        assert sum(bucket.count for bucket in found.facets[index.kind].buckets) == 4
        assert [hit.id for hit in ranked.scan(size=1)] == ["4", "1", "3"]

    def test_distance_and_pinned_sorts_continue_by_position(self, search) -> None:
        index = ConformancePlaceIndex
        nearby = search.order_by(index.location.by_distance(sift.GeoPoint(52.37, 4.9)))
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        for ranked in (nearby, pinned.order_by(index.price.asc())):
            expected = [hit.id for hit in ranked.execute()]
            first = ranked.page(1, size=1).execute()
            assert first.next_cursor
            rest = ranked.page(1, size=3).after(first.next_cursor).execute()
            assert [hit.id for hit in (*first.hits, *rest.hits)] == expected
            assert [hit.id for hit in ranked.scan(size=2)] == expected

    def test_nearest_counts_and_collapse_stop_at_k(self, search):
        index = ConformancePlaceIndex
        ranked = search.query(index.embedding.nearest((1, 0, 0), k=3))
        selected = ranked.facet(
            index.kind.terms(multi=True).select("apartment"), index.price.stats()
        )
        result = selected.collapse(index.kind).only(index.title).execute()
        assert [hit.id for hit in result] == ["4"]
        assert result.total == 1
        assert {b.value: b.count for b in result.facets[index.kind].buckets} == {
            "cottage": 1,
            "apartment": 2,
        }
        assert result.facets[index.price].stats.max == 200
        assert not ranked.facet_values(index.kind, "cab")

    def test_groups_keep_their_native_identity_with_pins(self, backend, loaded):
        search = loaded.ensure(
            backend,
            ShirtIndex,
            [
                shirt(i, brand, [])
                for i, brand in enumerate(("Best", "best", " Best ", "Acme", "acme"), 1)
            ],
        )
        ranked = search.order_by(ShirtIndex.rank.asc()).collapse(ShirtIndex.brand)
        expected = [hit.id for hit in ranked.execute()]
        pinned = ranked.query(sift.Pinned(("1",), sift.Everything()))
        assert [hit.id for hit in pinned.execute()] == expected

    def test_combinations_meilisearch_cant_run_are_refused(self, search) -> None:
        index = ConformancePlaceIndex
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        ordered = pinned.order_by(index.price.asc()).page(1, size=2)
        # A cursor from before the pins: the pages before it had none.
        fingerprint = cursor.sort_fingerprint(ordered.spec.sort, True)
        rest = ordered.after(cursor.encode([90, "3"], fingerprint)).execute()
        assert [hit.id for hit in rest] == ["1", "4"]
        nearest = search.query(index.embedding.nearest((0, 1, 0), k=2))
        with pytest.raises(UnsupportedFeature, match="nearest"):
            nearest.order_by(index.price.asc()).execute()

    def test_list_fields_tokenize_in_their_language(self, backend) -> None:
        class NotesIndex(sift.Index):
            tags = sift.ListField(sift.TextField(language="nl"))

            class Meta:
                name = "notes"

        localized = settings_for(NotesIndex, [])["localizedAttributes"]
        assert localized == [{"attributePatterns": ["tags"], "locales": ["nld"]}]

    def test_ids_too_long_for_a_key_are_refused(self, backend) -> None:
        index = ConformancePlaceIndex
        place = index.prepare({**PLACES[0], "id": "/" * 200})  # 600 characters
        with pytest.raises(DocumentError, match="document id"):
            backend.upsert(index, [place])

    @pytest.mark.usefixtures("changes_places")
    def test_ids_differing_in_case_stay_apart(self, backend, search) -> None:
        index = ConformancePlaceIndex
        places = [index.prepare({**PLACES[0], "id": key}) for key in ("Ab", "ab")]
        backend.upsert(index, places).wait()
        assert [
            hit.id for hit in search.filter(sift.DocumentIds(("Ab",))).execute()
        ] == ["Ab"]
        backend.delete(index, ["ab"]).wait()
        assert "Ab" in [hit.id for hit in search.execute()]

    def test_setup_writes_the_index_settings(self, backend) -> None:
        assert isinstance(backend, MeilisearchBackend)
        settings = backend.client.index(
            backend.index_uid(ConformancePlaceIndex)
        ).get_settings()
        assert settings["searchableAttributes"] == ["title", "body"]
        rules = settings["rankingRules"]
        assert rules[0] == "sort"
        assert rules.index("exactness") < rules.index("wordPosition")
        assert "sift_n_listed" in settings["sortableAttributes"]
        assert "_geo" in settings["filterableAttributes"]

    def test_boosts_multiply_the_ranking_score_and_order_equal_values(
        self, search
    ) -> None:
        index = ConformancePlaceIndex
        ranked = search.query("sea").boost_if(index.kind == "apartment", factor=0.5)
        found = ranked.boost_if(index.price == 200, factor=4).execute()
        plain = {hit.id: hit.score for hit in search.query("sea").execute()}
        factors = {"1": 1, "2": 2, "4": 0.5}
        scores = {hit.id: hit.score for hit in found}
        assert scores == pytest.approx(
            {key: plain[key] * factor for key, factor in factors.items()}
        )

    def test_boosts_by_value_name_the_alternative(self, backend, search) -> None:
        index = ConformancePlaceIndex
        by_price = search.boost(index.price)
        with pytest.raises(UnsupportedFeature, match="rankingRules"):
            by_price.execute()
        assert not backend.can_boost(index, by_price.spec)
        assert backend.can_boost(index, search.boost_if(index.price > 1, factor=2).spec)

    def test_documents_without_a_value_are_outside_a_condition(self, backend, loaded):
        search = loaded.ensure(backend, Goods, GOODS).page(1, size=len(GOODS))
        unsized = {str(row["id"]) for row in GOODS if row["size"] is None}
        assert set(ids(search.boost_if(Goods.size >= 0, factor=0.5))[:11]) == unsized
        assert set(ids(search.boost_if(~(Goods.size >= 0), factor=2))[:11]) == unsized

    def test_prefixes_blank_text_and_filter_syntax_as_conditions(
        self, search, tricky
    ) -> None:
        kind = ConformancePlaceIndex.kind
        started = ids(search.boost_if(kind.startswith("c"), factor=2))
        assert set(started[:2]) == {"1", "3"}
        assert search.boost_exact(kind).query('"').execute().total == 0
        label = ConformanceTrickyIndex.label
        for doc_id, value in TRICKY.items():
            ranked = tricky.boost_if(label == value, factor=2)
            assert ids(ranked)[0] in ids(tricky.filter(label == value)), doc_id

    def test_hooks_reach_every_part_of_a_boosted_search(self, search) -> None:
        index = ConformancePlaceIndex

        def cheap(query):
            clauses = (query.get("filter"), "price < 160")
            query["filter"] = [clause for clause in clauses if clause]

        for text in (None, "sea"):
            boosted = search.query(text).boost_if(index.price == 150, factor=9)
            found = boosted.native(cheap).facet(index.kind.terms()).execute()
            assert found.hits[0].id == "4"
            assert "2" not in {hit.id for hit in found}
            assert found.total == len(found) == (2 if text else 3)
            assert sum(b.count for b in found.facets[index.kind].buckets) == found.total

    def test_boosted_totals_go_past_the_engines_limit(self, search, backend) -> None:
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        backend.wait(live.update_pagination_settings({"maxTotalHits": 2}))
        try:
            boosted = search.boost_if(index.kind == "cabin", factor=3).cache(False)
            for found in (
                boosted.page(1, size=1).execute(),
                asyncio.run(boosted.page(1, size=1).aexecute()),
            ):
                assert [hit.id for hit in found] == ["3"]
                assert found.total == 4 and found.total_is_exact
        finally:
            backend.setup(index)

    def test_conditions_come_before_the_indexs_own_ranking_by_a_field(
        self, backend, loaded, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            popularity,
            "source",
            lambda index, keys: {key: int(key) / 100 for key in keys},
        )

        class Shelf(sift.Index):
            title = sift.TextField()
            kind = sift.KeywordField(filterable=True, facetable=True)
            row = sift.IntegerField(filterable=True, sortable=True)
            popularity = sift.PopularityField()

            class Meta:
                name = "sift_meili_shelf"

        rows = [
            {"id": n, "title": "Vase", "kind": "abc"[n % 3], "row": n // 10}
            for n in range(30)
        ]
        search = loaded.ensure(backend, Shelf, rows)
        a_then_b = search.boost_if(Shelf.kind == "a", factor=5).boost_if(
            Shelf.kind == "b", factor=2
        )
        expected = [
            str(n) for kind in range(3) for n in range(29, -1, -1) if n % 3 == kind
        ]
        everything = sift.UserQuery("-lamp")
        for ranked in (a_then_b, a_then_b.query("vase"), a_then_b.query(everything)):
            whole = ranked.page(1, size=30).facet(Shelf.kind.terms()).execute()
            assert [hit.id for hit in whole] == expected
            assert whole.total == 30 and whole.total_is_exact
            assert {b.count for b in whole.facets[Shelf.kind].buckets} == {10}
            pages = [ids(ranked.page(n, size=7)) for n in range(1, 6)]
            assert [key for page in pages for key in page] == expected
            assert [hit.id for hit in ranked.scan(size=7)] == expected
        assert asyncio.run(aids(a_then_b.page(3, size=8))) == expected[16:24]
        pinned = a_then_b.query(sift.Pinned(("2", "9"), sift.Everything()))
        rest = [key for key in expected if key not in ("2", "9")]
        assert ids(pinned.page(1, size=30)) == ["2", "9", *rest]
        assert ids(pinned.page(3, size=6)) == rest[10:16]
        for grouped in (
            a_then_b.collapse(Shelf.kind),
            a_then_b.order_by(Shelf.row.asc(), sift.score.desc()),
        ):
            with pytest.raises(UnsupportedFeature, match="ranks by a field"):
                grouped.execute()
            assert not backend.can_boost(Shelf, grouped.spec)
            assert grouped.query("vase").execute().hits
            # What a visitor types doesn't decide whether a search works.
            assert grouped.query(everything).execute().hits

        backend.set_stopwords(Shelf, frozenset({"the", "a"}))
        monkeypatch.setattr(stopwords.rules, "source", lambda *_: {"the", "a"})
        for typed in (
            sift.Match("the a"),
            sift.Match("the", operator=sift.Operator.AND),
            sift.Phrase("the a"),
            sift.UserQuery("a -lamp"),
            sift.Match("The A"),
            sift.UserQuery("THE -lamp"),
        ):
            ranked = a_then_b.query(typed)
            assert ids(ranked.page(1, size=30)) == expected, typed
            assert ids(ranked.page(3, size=8)) == expected[16:24], typed
            assert ranked.collapse(Shelf.kind).execute().total == 3
        # A last word that may go on is still looked for.
        assert ids(a_then_b.query(sift.Match("the v", prefix_last=True))) == (
            ids(a_then_b.query("vase"))
        )

    def test_popularity_joins_the_ranking_rules_on_setup(self, backend) -> None:
        def index(**fields):
            meta = type("Meta", (), {"name": "sift_meili_popular"})
            return type("Popular", (sift.Index,), {**fields, "Meta": meta})

        title = sift.TextField()
        plain = index(title=title)
        popular = index(title=title, popularity=sift.PopularityField())
        silent = index(title=title, popularity=sift.PopularityField(boost=0))
        live = backend.client.index(backend.index_uid(plain))
        backend.setup(plain)
        rules = live.get_ranking_rules()
        assert not any(":" in rule for rule in rules)
        for _ in range(2):
            backend.setup(popular)
            assert live.get_ranking_rules() == [*rules, "popularity:desc"]
        backend.setup(silent)
        assert live.get_ranking_rules() == rules
        # The project's own rules replace these.
        own = ["words", "popularity:desc", "typo"]
        backend.index_settings["rankingRules"] = own
        backend.setup(popular)
        assert live.get_ranking_rules() == own

    def test_stopwords_are_left_out_however_they_are_capitalised(
        self, backend, loaded, monkeypatch
    ) -> None:
        words = {"the", "ile", "nasıl", "i", "daß", "η", "l"}
        monkeypatch.setattr(stopwords.rules, "source", lambda *_: frozenset(words))

        class Shelf(sift.Index):
            title = sift.TextField()

            class Meta:
                name = "sift_meili_stopwords"

        titles = ("lamp", "Kitap", "Buch", "γάτα", "avion", "The Lamp", "Masse")
        rows = [{"id": n, "title": title} for n, title in enumerate(titles)]
        search = loaded.ensure(backend, Shelf, rows)

        def found(query):
            return sorted(ids(search.query(query)))

        for typed, expected in (
            ("The I lamp", ["0", "5"]),
            # Turkish has a dotted and a dotless i, each with its own capital.
            ("İle kitap", ["1"]),
            ("İLE KİTAP", ["1"]),
            ("NASIL KİTAP", ["1"]),
            ("DASS BUCH", ["2"]),
            ("Daß Buch", ["2"]),
            ("Η ΓΑΤΑ", ["3"]),
            ("L'avion", ["4"]),
            ("MASSE", ["6"]),
        ):
            assert found(sift.Match(typed, operator=sift.Operator.AND)) == expected
        for text in ('"The lamp"', '"the lamp"', "THE lamp", "lamp -Buch The"):
            assert found(sift.UserQuery(text)) == ["0", "5"], text
        assert found(sift.Phrase("The Lamp")) == found(sift.Phrase("the lamp"))

    def test_more_neighbours_than_can_be_boosted_leave_rules_out(
        self, backend, search
    ) -> None:
        index = ConformancePlaceIndex
        far = index.embedding.nearest((1, 0, 0), k=backend.max_total_hits + 1)
        cheap = index.price < 130
        for ranked in (search.query(far), search.query("sea").hybrid("sea", far)):
            boosted = ranked.boost_if(cheap, factor=3)
            assert not backend.can_boost(index, boosted.spec)
            with pytest.raises(UnsupportedFeature, match="boosting 1001 neighbours"):
                boosted.execute()
            lifted = ranked.spec.lifted(*boosted.spec.boosts)
            assert [h.id for h in backend.execute(index, lifted)] == ids(ranked)
        assert backend.can_boost(
            index,
            search.query(index.embedding.nearest((1, 0, 0), k=5))
            .boost_if(cheap, factor=3)
            .spec,
        )

    def test_whole_codes_beside_an_order_and_popularity(
        self, backend, loaded, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            popularity, "source", lambda index, keys: dict.fromkeys(keys, 0.5)
        )

        class Tools(sift.Index):
            title = sift.TextField()
            code = sift.KeywordField(searchable=True, filterable=True)
            price = sift.IntegerField(filterable=True, sortable=True)
            popularity = sift.PopularityField()

            class Meta:
                name = "sift_meili_tools"

        rows = [
            {"id": n, "title": "Lamp", "code": f"c{n}", "price": n // 2}
            for n in range(4)
        ]
        rows.append({"id": 9, "title": "Saw", "code": "lamp", "price": 0})
        search = loaded.ensure(backend, Tools, rows).query("lamp")
        ordered = search.order_by(Tools.price.asc(), sift.score.desc())
        for ranked in (
            ordered.boost_if(Tools.code == "c1", factor=5),
            ordered.boost_if(Tools.code == "c1", factor=5).boost_exact(Tools.code),
        ):
            found = ranked.execute()
            assert found.total == 5
            assert [hit.doc.price for hit in found] == [0, 0, 0, 1, 1]
            assert [hit.id for hit in found][:3] == ["9", "1", "0"]
            assert [hit.id for hit in ranked.scan(size=2)] == [h.id for h in found]
        # Codes alone, which are found without any words to score.
        codes = search.boost_if(Tools.price == 0, factor=2)
        assert ids(codes)[0] == "9"
