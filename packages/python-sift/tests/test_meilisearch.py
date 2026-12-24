"""Meilisearch runs the shared suite plus its own mapping tests."""

import asyncio
import datetime as dt
import threading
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
from python_sift.query import cursor, minimum
from python_sift.testing import (
    PLACES,
    BackendConformance,
    ConformancePlaceIndex,
)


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
        if "facets" in queries[0]:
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


def brands_with(backend, prefix, size=10):
    spec = ShirtIndex.search().spec
    found = backend.facet_values(ShirtIndex, spec, "brand", prefix, size)
    return [(bucket.value, bucket.count) for bucket in found]


def test_a_raised_facet_limit_the_server_lacks_doesnt_hide_values(live):
    backend, index = live({"max_values_per_facet": 1000}, max_values=3)
    assert brands_with(backend, "z") == [("zeta", 2), ("zinc", 1)]
    assert brands_with(backend, "z", size=1) == [("zeta", 2)]
    assert index.asked[:4] == ["faceting", "counts", "pagination", "documents"]
    # A complete distribution doesn't need the documents.
    backend, index = live({"max_values_per_facet": 3}, max_values=1000)
    assert brands_with(backend, "z") == [("zeta", 2), ("zinc", 1)]
    assert index.asked == ["faceting", "counts", "pagination"]
    index.asked.clear()
    backend.execute(ShirtIndex, ShirtIndex.search().spec)
    assert index.asked == ["documents", "pagination"]


def test_plain_searches_check_the_current_server_window(live):
    backend, index = live({"max_total_hits": 5000}, max_values=3, max_hits=3)
    spec = ShirtIndex.search().page(1, size=1).spec
    clipped = backend.execute(ShirtIndex, spec)
    assert clipped.total == 3 and not clipped.total_is_exact
    index.max_hits = 10
    complete = asyncio.run(backend.aexecute(ShirtIndex, spec))
    assert complete.total == len(BRANDS) and complete.total_is_exact


def test_search_only_keys_keep_hits_but_cannot_verify_totals(live, monkeypatch):
    backend, index = live(max_values=3)

    def forbidden():
        response = requests.Response()
        response.status_code = 403
        response._content = b'{"message": "forbidden"}'
        raise MeilisearchApiError("forbidden", response)

    monkeypatch.setattr(index, "get_pagination_settings", forbidden)
    found = backend.execute(ShirtIndex, ShirtIndex.search().spec)
    assert len(found) == len(BRANDS) and not found.total_is_exact


def test_a_raised_total_the_server_lacks_isnt_taken_for_every_document(live):
    backend, index = live({"max_total_hits": 5000}, max_values=3, max_hits=6)
    with pytest.raises(UnsupportedFeature, match="sift setup"):
        brands_with(backend, "z")
    assert index.asked == ["faceting", "counts", "pagination"]
    index.max_hits = 7
    assert brands_with(backend, "z") == [("zeta", 2), ("zinc", 1)]


def test_missing_selections_below_the_live_facet_limit_have_zero_matches(live):
    backend, index = live(
        {"max_values_per_facet": 1}, brands=["acme"] * 1001, max_values=2
    )
    brand = ShirtIndex.brand.terms(multi=True)
    shirts = ShirtIndex.search("linen")
    backend.execute(ShirtIndex, shirts.facet(brand.select("acme")).spec)
    assert index.asked == ["documents", "counts"]
    index.asked.clear()
    found = backend.execute(ShirtIndex, shirts.facet(brand.select("absent")).spec)
    assert found.facets["brand"].buckets[-1] == sift.Bucket("absent", 0, True)
    assert index.asked == ["documents", "counts", "faceting"]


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
    assert index.asked == ["counts", "pagination"]


def test_capped_selected_counts_group_spellings_per_document(live, monkeypatch):
    backend, server = live(max_values=1)
    places = ConformancePlaceIndex
    spec = places.search().facet(places.amenities.terms(multi=True).select("wifi")).spec
    counts = {"amenities": {"garden": 3}}
    answers = iter(
        [
            [{"hits": [], "totalHits": 0}, {"facetDistribution": counts}],
            [
                {
                    "hits": [
                        {"sift_id": "1", "amenities": ["wifi", "WiFi"]},
                        {"sift_id": "2", "amenities": ["WIFI"]},
                    ],
                    "totalHits": 2,
                }
            ],
        ]
    )
    monkeypatch.setattr(backend, "_multi", lambda queries: next(answers))
    found = backend.execute(places, spec)
    assert found.facets["amenities"].buckets[-1] == sift.Bucket("wifi", 2, True)
    assert server.asked == ["faceting", "pagination"]


def test_missing_selections_share_the_hierarchys_live_limit(live):
    class Catalogue(sift.Index):
        categories = sift.HierarchyField()
        brand = sift.KeywordField(facetable=True, filterable=True)

        class Meta:
            name = "meili_live_categories"

    backend, index = live(max_values=20)
    spec = (
        Catalogue.search()
        .facet(
            Catalogue.categories.hierarchy("Office"),
            Catalogue.brand.terms(multi=True).select("absent"),
        )
        .spec
    )
    found = asyncio.run(backend.aexecute(Catalogue, spec))
    assert found.facets["categories"].bucket_limit == 20
    assert Catalogue.categories.tree(found)[0].count == 0
    assert index.asked == ["documents", "counts", "counts", "faceting", "pagination"]


def test_capped_selected_counts_need_every_hit_under_the_live_limit(live, monkeypatch):
    backend, index = live({"max_total_hits": 5000}, max_values=2, max_hits=3)
    spec = (
        ShirtIndex.search("linen")
        .facet(ShirtIndex.brand.terms(multi=True).select("zeta"))
        .spec
    )
    with pytest.raises(UnsupportedFeature, match="max_total_hits"):
        backend.execute(ShirtIndex, spec)
    assert index.asked == ["documents", "counts", "faceting", "pagination", "documents"]
    index.max_hits = 7
    caller = threading.get_ident()

    def off_loop(read):
        def checked():
            assert threading.get_ident() != caller
            return read()

        return checked

    for name in ("get_faceting_settings", "get_pagination_settings"):
        monkeypatch.setattr(index, name, off_loop(getattr(index, name)))
    found = asyncio.run(backend.aexecute(ShirtIndex, spec))
    assert sift.Bucket("zeta", 2, True) in found.facets["brand"].buckets
    assert "zeta" not in found.raw[1]["facetDistribution"]["brand"]


def test_hybrid_facet_queries_use_the_whole_window_and_only_fetch_ids(
    live, monkeypatch
):
    backend, server = live({"max_total_hits": 17}, max_values=100, max_hits=2)
    places = ConformancePlaceIndex
    near = places.embedding.nearest((1, 0, 0), k=2)
    spec = (
        places.search()
        .hybrid("forest", near)
        .facet(
            places.kind.terms(multi=True).select("cottage", "cabin"),
            places.price.histogram(interval=100),
            places.listed.ranges([(None, DAY)]),
        )
        .page(2, size=1)
        .spec
    )
    sent = []
    hits = [{"sift_id": "3"}, {"sift_id": "1"}]
    main = {"hits": hits, "totalHits": 2, "semanticHitCount": 1}
    kinds = {"kind": {"cabin": 1, "cottage": 1, "apartment": 2}}
    answers = iter(
        [
            [
                main,
                {"facetDistribution": kinds},
                {**main, "facetStats": {"price": {"min": 90, "max": 120}}},
                {"totalHits": 1},
            ],
            [{"totalHits": 1}, {"totalHits": 1}],
        ]
    )

    def answer(queries):
        sent.append(queries)
        return next(answers)

    monkeypatch.setattr(backend, "_multi", answer)
    found = backend.execute(places, spec)
    assert [h.id for h in found] == ["1"]
    assert found.raw[0] == main
    assert len(found.raw[0]["hits"]) == 2
    assert [b.count for b in found.facets["price"].buckets] == [1, 1]
    assert not found.total_is_exact
    assert server.asked == ["pagination"]
    (ranked, terms, stats, span), buckets = sent
    assert ranked["hitsPerPage"] == 17
    for query in [terms, stats, span, *buckets]:
        assert query["hybrid"] == ranked["hybrid"]
        assert query["page"] == 1 and query["hitsPerPage"] == 17
        assert query["attributesToRetrieve"] == ["sift_id"]


def test_hybrid_ranges_refuse_capped_or_uncertain_counts(live, monkeypatch):
    backend, _ = live(max_values=100, max_hits=2)
    places = ConformancePlaceIndex
    near = places.embedding.nearest((1, 0, 0), k=2)
    search = places.search().facet(places.price.ranges([(None, 100)]))
    main = {
        "hits": [{"sift_id": "1"}, {"sift_id": "2"}],
        "totalHits": 2,
        "semanticHitCount": 0,
    }
    bucket = {"totalHits": 1}
    monkeypatch.setattr(backend, "_multi", lambda queries: [main, bucket])
    with pytest.raises(UnsupportedFeature, match="skipped semantic search"):
        backend.execute(places, search.hybrid("sea", near).spec)
    lexical = search.hybrid("sea", near, semantic_ratio=0)
    found = backend.execute(places, lexical.spec)
    assert found.facets["price"].buckets[0].count == 1
    main["semanticHitCount"] = 1
    bucket["totalHits"] = 2
    with pytest.raises(UnsupportedFeature, match="capped hybrid facet bucket"):
        backend.execute(places, search.hybrid("sea", near).spec)


def test_native_hooks_count_their_actual_hybrid_ids_without_returning_hits(
    live, monkeypatch
):
    backend, _ = live(max_values=100)
    places = ConformancePlaceIndex
    near = places.embedding.nearest((1, 0, 0), k=2)
    spec = (
        places.search()
        .hybrid("forest", near)
        .facet(places.price.stats())
        .native(lambda query: {**query, "filter": 'kind = "cabin"'})
        .spec
    )
    sent = []

    def answer(queries):
        sent.append(queries)
        if len(sent) == 1:
            return [{"hits": [{"sift_id": "3"}], "totalHits": 1}]
        return [{"facetStats": {"price": {"min": 90, "max": 90}}}]

    monkeypatch.setattr(backend, "_multi", answer)
    found = backend.execute(places, spec)
    assert found.facets["price"].stats == sift.Stats(90, 90)
    (main,), (stats,) = sent
    assert main["filter"] == 'kind = "cabin"'
    assert stats["filter"] == 'sift_key IN ["3"]'
    assert stats["hitsPerPage"] == 0 and "hybrid" not in stats


def test_facet_values_are_counted_again_once_when_documents_change(live):
    backend, index = live(max_values=3)
    index.written_after_counting = ["zinc"]
    assert brands_with(backend, "zi") == [("zinc", 2)]
    assert index.asked.count("counts") == index.asked.count("documents") == 2
    index.asked.clear()
    index.written_after_counting = ["zinc"] * 3
    with pytest.raises(UnsupportedFeature):
        brands_with(backend, "zi")
    assert index.asked.count("counts") == index.asked.count("documents") == 2


class CountsOnly:
    """A store that has evicted every page of documents."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, timeout):
        if not isinstance(value, sift.Results) or value.spec.facets:
            self.data[key] = value

    async def aget(self, key):
        return self.get(key)

    async def aset(self, key, value, timeout):
        self.set(key, value, timeout)


def test_cached_facet_counts_are_checked_against_the_documents(live):
    backend, index = live(max_values=3)
    backend.cache = sift.ResultCache(store=CountsOnly())
    assert brands_with(backend, "zi") == [("zinc", 1)]
    index.brands.append("zinc")
    index.asked.clear()
    assert brands_with(backend, "zi") == [("zinc", 2)]
    assert index.asked == ["faceting", "pagination", "documents", "counts", "documents"]
    # Counts cached under the old limit aren't complete under a new one.
    index.max_values = 1000
    index.asked.clear()
    assert brands_with(backend, "zi") == [("zinc", 2)]
    assert index.asked == ["faceting", "counts", "pagination"]


def test_a_cached_total_past_the_limit_is_counted_again(live):
    backend, index = live(max_values=3, max_hits=6)
    backend.cache = sift.ResultCache(store=CountsOnly())
    for _ in range(2):
        with pytest.raises(UnsupportedFeature):
            brands_with(backend, "z")
    del index.brands[0]
    assert brands_with(backend, "z") == [("zeta", 2), ("zinc", 1)]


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

    def test_facet_values_follow_the_limits_the_server_has(self, shirts) -> None:
        backend = shirts.get_backend()
        live = backend.client.index(backend.index_uid(ShirtIndex))
        backend.wait(live.update_faceting_settings({"maxValuesPerFacet": 1}))
        for field, prefix, expected in (
            (ShirtIndex.brand, "z", [("zeta", 2)]),
            (ShirtIndex.options.size, "s", [("S", 3)]),
        ):
            found = shirts.facet_values(field, prefix)
            assert [(b.value, b.count) for b in found] == expected
        backend.wait(live.update_pagination_settings({"maxTotalHits": 5}))
        with pytest.raises(UnsupportedFeature, match="sift setup"):
            shirts.facet_values(ShirtIndex.brand, "z")
        backend.setup(ShirtIndex)
        found = shirts.facet_values(ShirtIndex.brand, "z")
        assert [(b.value, b.count) for b in found] == [("zeta", 2)]

    def test_only_capped_distributions_need_a_selected_recount(self, shirts) -> None:
        backend = shirts.get_backend()
        live = backend.client.index(backend.index_uid(ShirtIndex))
        brand = ShirtIndex.brand.terms(multi=True)
        search = shirts.query("linen").cache(False)
        backend.wait(live.update_pagination_settings({"maxTotalHits": 5}))
        try:
            absent = search.facet(brand.select("absent")).execute()
            assert absent.facets["brand"].buckets[-1] == sift.Bucket("absent", 0, True)
            backend.wait(live.update_faceting_settings({"maxValuesPerFacet": 1}))
            selected = search.facet(brand.select("zeta"))
            with pytest.raises(UnsupportedFeature, match="max_total_hits"):
                selected.execute()
            backend.wait(live.update_pagination_settings({"maxTotalHits": 6}))
            found = asyncio.run(selected.aexecute())
            assert found.facets["brand"].buckets[-1] == sift.Bucket("zeta", 2, True)
            assert found.raw[1]["facetDistribution"]["brand"] == {"acme": 3}
        finally:
            backend.setup(ShirtIndex)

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

    def test_hybrid_pages_keep_the_raw_engine_window(self, search):
        near = ConformancePlaceIndex.embedding.nearest((1, 0, 0), k=2)
        found = search.hybrid("forest", near).page(2, size=1).execute()
        assert len(found) == 1
        assert len(found.raw["hits"]) == found.total == 4
        assert found.hits[0].id == str(found.raw["hits"][1]["sift_id"])

    def test_hybrid_facets_count_semantic_only_matches(self, search):
        index = ConformancePlaceIndex
        near = index.embedding.nearest((1, 0, 0), k=2)
        # Only the cabin contains "forest". Both apartments match by vector alone.
        ranked = (
            search.hybrid("forest", near)
            .only(index.title)
            .facet(
                index.kind.terms(multi=True).select("cabin", "apartment"),
                index.price.ranges([(None, 100), (100, 150), (150, None)], stats=True),
                index.listed.histogram(interval=sift.CalendarInterval.MONTH),
            )
            .page(2, size=1)
            .cache(False)
        )
        for found in (ranked.execute(), asyncio.run(ranked.aexecute())):
            assert len(found) == 1
            assert {h["sift_id"] for h in found.raw[0]["hits"]} == {"2", "3", "4"}
            assert {b.value: b.count for b in found.facets[index.kind].buckets} == {
                "apartment": 2,
                "cabin": 1,
                "cottage": 1,
            }
            prices = found.facets[index.price]
            assert prices.stats == sift.Stats(90, 200)
            assert [b.count for b in prices.buckets] == [1, 0, 2]
            assert {b.value: b.count for b in found.facets[index.listed].buckets} == {
                dt.date(2026, 2, 1): 2,
                dt.date(2026, 3, 1): 1,
            }

    def test_live_limit_prevents_partial_rankings_and_is_shared_by_word_probes(
        self, backend, search, monkeypatch
    ):
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        combined = search.query(sift.Match("sea forest", at_least=1)).cache(False)
        backend.wait(live.update_pagination_settings({"maxTotalHits": 2}))
        try:
            page = search.page(1, size=1).cache(False).execute()
            assert page.total == 2 and not page.total_is_exact
            with pytest.raises(UnsupportedFeature, match="inexact total"):
                asyncio.run(combined.aexecute())
            with pytest.raises(UnsupportedFeature):
                search.boost(index.price).cache(False).execute()
        finally:
            backend.setup(index)
        reads = []
        original = type(live).get_pagination_settings

        def capture(server):
            reads.append(server)
            return original(server)

        monkeypatch.setattr(type(live), "get_pagination_settings", capture)
        assert asyncio.run(combined.aexecute()).total == 4
        assert len(reads) == 1

    def test_numeric_buckets_refuse_live_pagination_cap(self, backend, search):
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        backend.wait(live.update_pagination_settings({"maxTotalHits": 3}))
        try:
            for facet in (
                index.price.ranges([(None, 500)]),
                index.price.histogram(interval=500),
            ):
                with pytest.raises(UnsupportedFeature, match="capped.*bucket"):
                    search.facet(facet).cache(False).execute()
            narrow = search.facet(
                index.price.ranges([(None, 100), (100, 175), (175, None)])
            )
            found = asyncio.run(narrow.cache(False).aexecute())
            assert not found.total_is_exact
            assert [b.count for b in found.facets[index.price].buckets] == [1, 2, 1]
        finally:
            backend.setup(index)

    def test_hybrid_numeric_facets_can_count_beyond_the_hit_window(
        self, backend, search
    ):
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        near = index.embedding.nearest((1, 0, 0), k=2)
        ranked = search.hybrid("forest", near).page(1, size=1).cache(False)
        faceted = ranked.facet(
            index.price.ranges([(None, 120), (120, 200), (200, None)], stats=True),
            index.listed.histogram(interval=sift.CalendarInterval.MONTH),
        )
        backend.wait(live.update_pagination_settings({"maxTotalHits": 3}))
        try:
            for found in (faceted.execute(), asyncio.run(faceted.aexecute())):
                assert found.total == 3 and not found.total_is_exact
                assert found.raw["semanticHitCount"] > 0
                prices = found.facets[index.price]
                assert prices.stats == sift.Stats(90, 200)
                assert [b.count for b in prices.buckets] == [1, 2, 1]
                assert [b.count for b in found.facets[index.listed].buckets] == [
                    1,
                    2,
                    1,
                ]
            with pytest.raises(UnsupportedFeature, match="capped hybrid facet bucket"):
                ranked.facet(index.price.ranges([(None, 200)])).execute()
            with pytest.raises(UnsupportedFeature, match="capped hybrid facet bucket"):
                ranked.facet(index.price.histogram(interval=500)).execute()
        finally:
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

    def test_minimum_match_refuses_words_with_too_many_matches(
        self, search, monkeypatch
    ):
        monkeypatch.setattr(minimum, "MAX_HITS", 2)
        # Three places have "sea", which is enough for a result by itself.
        with pytest.raises(UnsupportedFeature, match="over 2 matches"):
            search.query(sift.Match("sea forest", at_least=1)).execute()
        # Only the cottage has both, found by its "seaside".
        both = search.query(sift.Match("sea seaside", at_least=2)).execute()
        assert [hit.id for hit in both] == ["1"]
        assert both.total_is_exact

    def test_boosts_refuse_an_inexact_total(self, search, backend, monkeypatch):
        monkeypatch.setattr(backend, "max_total_hits", 4)
        with pytest.raises(UnsupportedFeature, match="inexact total"):
            search.boost(ConformancePlaceIndex.price).execute()

    def test_pinned_documents_lead_the_first_page_only(self, search) -> None:
        pinned = search.query(sift.Pinned(("3", "2"), sift.Match("sea")))
        first = [hit.id for hit in pinned.page(1, size=3).execute()]
        second = pinned.page(2, size=3).execute()
        assert first[:2] == ["3", "2"]
        assert len(first) + len(second.hits) == 4 and second.total == 4

    def test_pins_cannot_be_reordered_from_a_clipped_lookup(self, backend, search):
        index = ConformancePlaceIndex
        live = backend.client.index(backend.index_uid(index))
        backend.wait(live.update_pagination_settings({"maxTotalHits": 2}))
        try:
            ranked = search.query(sift.Pinned(("4", "3", "2"), sift.Everything()))
            with pytest.raises(UnsupportedFeature, match="incomplete set of pinned"):
                ranked.page(1, size=1).cache(False).execute()
            narrowed = ranked.filter(index.price < 120).cache(False)
            assert [hit.id for hit in narrowed.execute()] == ["3"]
        finally:
            backend.setup(index)

    def test_pinned_documents_lead_sorted_hits(self, search) -> None:
        index = ConformancePlaceIndex
        pinned = search.query(sift.Pinned(("2",), sift.Everything()))
        ordered = pinned.order_by(index.price.asc()).execute()
        assert [hit.id for hit in ordered] == ["2", "3", "1", "4"]

    @pytest.mark.parametrize("pins", [("4",), ("4", "2")])
    def test_pins_lead_their_group_only_once(self, search, pins, backend, monkeypatch):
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
        monkeypatch.setattr(backend, "_hit_limit", lambda index: 4)
        with pytest.raises(UnsupportedFeature, match="without all matches"):
            ranked.execute()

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

    def test_nearest_counts_and_collapse_stop_at_k(self, backend, search, monkeypatch):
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
        monkeypatch.setattr(backend, "_hit_limit", lambda index: 2)
        with pytest.raises(UnsupportedFeature, match="all nearest"):
            selected.execute()

    def test_combined_rankings_keep_native_facet_identity(
        self, backend, loaded, monkeypatch
    ):
        from python_sift.grouping import group_hits

        search = loaded.ensure(
            backend,
            ShirtIndex,
            [
                shirt(i, brand, [])
                for i, brand in enumerate(("Acme", "Beta", "acme", " ACME "), 1)
            ],
        )
        brand = ShirtIndex.brand
        combined = search.query(sift.Match("linen shirt", at_least=2))
        monkeypatch.setattr(minimum, "_ids_at_once", lambda backend: 2)
        selected = combined.facet(brand.terms(multi=True).select("ACME")).execute()
        assert selected.total == 3
        assert selected.facets[brand].buckets == (
            sift.Bucket("ACME", 3, True),
            sift.Bucket("Beta", 1),
        )
        assert combined.collapse(brand).execute().total == 2
        assert search.boost(ShirtIndex.rank).collapse(brand).execute().total == 2
        assert sorted(group.total for group in group_hits(search, brand).groups) == [
            1,
            3,
        ]
        live = backend.client.index(backend.index_uid(ShirtIndex))
        backend.wait(live.update_faceting_settings({"maxValuesPerFacet": 1}))
        try:
            for ranked in (search, combined):
                assert [b.count for b in ranked.facet_values(brand, "ac")] == [3]
        finally:
            backend.setup(ShirtIndex)

    def test_blank_groups_keep_their_native_identity_with_pins(self, backend, loaded):
        search = loaded.ensure(
            backend,
            ShirtIndex,
            [
                shirt(i, brand, [])
                for i, brand in enumerate(("", "", " ", "Acme", "acme"), 1)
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
        fingerprint = cursor.sort_fingerprint(ordered.spec.sort, True)
        with pytest.raises(UnsupportedFeature, match="pinned"):
            ordered.after(cursor.encode([90, "3"], fingerprint)).execute()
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
