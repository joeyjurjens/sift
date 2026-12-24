"""Solr runs the shared suite plus its own tests."""

import asyncio

import pytest

import python_sift as sift
from python_sift.backends.solr.schema import MANAGED, schema_for
from python_sift.backends.solr.values import solr_name
from python_sift.exceptions import BackendError, InvalidCursor, UnsupportedFeature
from python_sift.query import cursor
from python_sift.testing import (
    PLACES,
    PRODUCTS,
    BackendConformance,
    ConformancePlaceIndex,
    ConformanceProductIndex,
)
from python_sift.text.analysis import PRESETS

pytestmark = pytest.mark.containers


class TestSolrBackend(BackendConformance):
    def test_keyword_range_needs_one_value_between_both_edges(self, backend, loaded):
        class Labels(sift.Index):
            tags = sift.ListField(sift.KeywordField(), filterable=True)

            class Meta:
                name = "sift_label_ranges"

        labels = loaded.ensure(
            backend,
            Labels,
            [
                {"id": 1, "tags": ["a", "z"]},
                {"id": 2, "tags": ["b\\", "z"]},
                {"id": 3, "tags": ["b", "c"]},
                {"id": 4, "tags": ["", "z"]},
            ],
        )
        for bounds, expected in [
            (("b", "c"), {"2", "3"}),
            (("b\\", "b\\"), {"2"}),
            (("", ""), {"4"}),
            (("a", ""), set()),
        ]:
            found = labels.filter(tags__range=bounds).execute()
            assert {hit.id for hit in found} == expected

    @pytest.fixture
    def alias(self, solr_backend: str) -> str:
        return solr_backend

    def test_managed_stopwords_with_url_syntax_are_replaced(self, backend) -> None:
        """Solr decodes a managed word's URL path twice: ``+`` and ``%``."""
        index = ConformancePlaceIndex
        words = frozenset({"c++", "50%", "a/b", "x y", "é"})
        try:
            backend.set_stopwords(index, words)
            backend.set_stopwords(index, frozenset({"quiet"}))
            (collection,) = backend._collections_of(index)
            path = f"/{collection}/schema/analysis/stopwords/{MANAGED}"
            listed = backend._call("GET", path)["wordSet"]["managedList"]
            assert listed == ["quiet"]
        finally:
            backend.setup(index)

    def test_pinned_nearest_filters_candidates_before_selecting_neighbors(self, search):
        index = ConformancePlaceIndex
        nearest = index.embedding.nearest((1, 0, 0), k=2)
        found = search.query(sift.Pinned(("3",), nearest)).filter(index.price != 150)
        assert [hit.id for hit in found.execute()] == ["3", "1", "2"]

    def test_native_hook_receives_the_request_body(self, search) -> None:
        def only_cabins(body):
            return {**body, "filter": [*body["filter"], "kind:cabin"]}

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_cursors_walk_a_distance_sort(self, search) -> None:
        index = ConformancePlaceIndex
        utrecht = sift.GeoPoint(52.09, 5.12)
        walk = search.order_by(index.location.by_distance(utrecht)).page(1, size=1)
        seen, page = [], walk.execute()
        while True:
            seen += [hit.id for hit in page]
            if page.next_cursor is None:
                break
            page = walk.after(page.next_cursor).execute()
        assert seen == ["3", "1", "2", "4"]

    def test_refused_cursors_raise_invalid_cursor_sync_and_async(self, search) -> None:
        ordered = search.order_by(ConformancePlaceIndex.price.asc())
        fingerprint = cursor.sort_fingerprint(ordered.spec.sort, False)
        forged = ordered.after(cursor.encode([90, "not-a-cursor-mark"], fingerprint))
        with pytest.raises(InvalidCursor):
            forged.execute()
        with pytest.raises(InvalidCursor):
            asyncio.run(forged.aexecute())

    @pytest.mark.usefixtures("changes_places")
    def test_ids_with_commas_are_found_whole(self, backend, search) -> None:
        index = ConformancePlaceIndex
        backend.upsert(index, [index.prepare({**PLACES[0], "id": "sku,12"})]).wait()
        found = search.filter(sift.DocumentIds(("sku,12",))).execute()
        assert [hit.id for hit in found] == ["sku,12"]
        assert search.filter(sift.DocumentIds(("sku",))).execute().total == 0

    def test_numeric_histograms_are_capped(self, search) -> None:
        tiny = ConformancePlaceIndex.price.histogram(interval=0.01)
        with pytest.raises(UnsupportedFeature, match="buckets"):
            search.facet(tiny).execute()
        with pytest.raises(UnsupportedFeature, match="buckets"):
            asyncio.run(search.facet(tiny).aexecute())

    def test_deleting_a_document_removes_its_elements(self, backend) -> None:
        index = ConformanceProductIndex
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(PRODUCTS)).wait()
        backend.delete(index, ["1"]).wait()
        red = index.variants.match(index.variants.color == "red")
        found = index.search().using(backend.alias).filter(red).execute()
        assert [hit.id for hit in found] == ["2"]
        everything = backend.client.post(
            f"/{backend.alias_name(index)}/query", json={"query": "*:*", "limit": 0}
        ).json()
        assert everything["response"]["numFound"] == 5, "2 and 3, plus 2's elements"
        backend.clear(index).wait()

    def test_setup_leaves_an_unchanged_schema_alone(
        self, backend, search, monkeypatch
    ) -> None:
        index = ConformancePlaceIndex
        changes = []
        call = backend._call

        def recording(method, path, **kwargs):
            if method == "POST" and path.endswith("/schema"):
                changes.append(kwargs.get("json"))
            return call(method, path, **kwargs)

        monkeypatch.setattr(backend, "_call", recording)
        backend.setup(index)
        assert changes == [], "Solr lists the types and fields as sift sent them"

    @pytest.mark.usefixtures("changes_places")
    def test_documents_are_indexed_as_sent_without_guessed_fields(
        self, backend
    ) -> None:
        """The _default configset's schemaless chain would add a guessed
        field for an unknown value and drop empty strings."""
        index = ConformancePlaceIndex
        (collection,) = backend._collections_of(index)
        with pytest.raises(BackendError, match="unknown field"):
            backend._call(
                "POST",
                f"/{collection}/update",
                json=[{"id": "guessed", "sift_unknown": 5}],
            )
        listed = backend._call("GET", f"/{collection}/schema/fields")["fields"]
        assert "sift_unknown" not in {spec["name"] for spec in listed}
        backend.upsert(index, [index.prepare({**PLACES[0], "kind": ""})]).wait()
        found = index.search().using(backend.alias).filter(index.kind == "")
        assert [hit.id for hit in found.execute()] == ["1"]

    def test_child_ids_never_collide_with_a_parent_id(self, backend) -> None:
        """Elements are child documents with ids of their own; a parent id
        spelled like one stays a document of its own."""
        index = ConformanceProductIndex
        backend.setup(index)
        backend.clear(index).wait()
        first = PRODUCTS[0]  # two variants, two sale periods
        lookalikes = [{**first, "id": f"1!variants!{n}"} for n in range(2)]
        backend.upsert(index, index.prepare_many([first, *lookalikes])).wait()
        everything = backend.client.post(
            f"/{backend.alias_name(index)}/query", json={"query": "*:*", "limit": 0}
        ).json()
        assert everything["response"]["numFound"] == 3 * 5, "each with 4 elements"
        backend.delete(index, ["1"]).wait()
        found = index.search().using(backend.alias).execute()
        assert sorted(hit.id for hit in found) == ["1!variants!0", "1!variants!1"]
        backend.clear(index).wait()

    def test_ids_with_nul_characters_are_refused_before_writing(self, backend) -> None:
        """Child documents' ids join the parent's id and the element's place
        with NUL characters, so no parent id may contain one."""
        index = ConformancePlaceIndex
        with pytest.raises(sift.DocumentError, match="NUL"):
            backend.upsert(index, [index.prepare({**PLACES[0], "id": "a\x00b"})])

    def test_fields_named_like_solrs_own_are_fields_of_their_own(self, backend) -> None:
        """``id`` is Solr's unique key, ``score`` its relevance; an index (a
        Wagtail page's ``search_fields``) may still declare them."""

        class PageIndex(sift.Index):
            id = sift.IntegerField(filterable=True, sortable=True)
            score = sift.FloatField(filterable=True, sortable=True)
            title = sift.TextField()

            class Meta:
                name = "solr_own_names"
                backends = (backend.alias,)

        pages = [
            {"id": 7, "score": 0.5, "title": "Night trains"},
            {"id": 8, "score": 0.9, "title": "Day trains"},
        ]
        backend.setup(PageIndex)
        try:
            backend.upsert(PageIndex, PageIndex.prepare_many(pages)).wait()
            search = PageIndex.search().query("trains")
            seven = search.filter(PageIndex.id == 7).execute()
            assert [hit.id for hit in seven] == ["7"]
            by_score = search.order_by(PageIndex.score.desc()).execute()
            assert [hit.doc.id for hit in by_score] == [8, 7]
        finally:
            backend.clear(PageIndex).wait()

    def test_analyzer_previews_leave_no_field_types_behind(self, backend) -> None:
        collection = backend.analysis_collection()

        def types() -> list[str]:
            listed = backend.client.get(f"/{collection}/schema/fieldtypes").json()
            return [spec["name"] for spec in listed["fieldTypes"]]

        before = types()
        assert backend.explain(PRESETS["standard"], "Lamps")[-1].tokens == ("lamps",)
        assert types() == before


def test_schema_fields_follow_the_index():
    _types, fields = schema_for(ConformancePlaceIndex)
    by_name = {spec["name"]: spec for spec in fields}
    assert by_name["kind"]["type"] == "string"
    assert by_name["amenities"]["multiValued"] is True
    assert by_name["price"]["type"] == "plong"
    assert solr_name("author.name") == "author__name"
