"""What an admin configures: changed and added fields, value groups, and variants."""

from collections.abc import Generator
from contextlib import contextmanager

import pytest

from python_sift import configuration
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.configuration import AddedField, FieldSettings, IndexSettings
from python_sift.query.nodes import Autocomplete, DocumentIds, Match
from python_sift.query.search import Search
from python_sift.schema.grouping import Grouping, ValueGroup
from python_sift.schema.index import Index
from python_sift.testing.base import ConformanceBase, ids, requires
from python_sift.testing.documents import (
    PLACES,
    ConformancePlaceIndex,
    ConformanceTitledIndex,
)


@contextmanager
def configured(
    backend: BaseBackend, index: type[Index], settings: IndexSettings
) -> Generator[None]:
    """``index`` configured with ``settings`` and set up for them; then the
    configuration as it was (an app's own, say), set up again."""
    previous = configuration.provider
    configuration.use(lambda configured: settings if configured is index else None)
    try:
        backend.setup(index)
        yield
    finally:
        configuration.use(previous)
        backend.setup(index)


class ConfiguredConformance(ConformanceBase):
    @pytest.mark.usefixtures("changes_places")
    def test_configuration_changes_and_adds_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Configuration changes fields and adds some, on every backend."""
        index = ConformancePlaceIndex
        settings = IndexSettings(
            fields={
                "body": FieldSettings(searchable=False),
                "kind": FieldSettings(label="Type"),
            },
            added=(
                AddedField(
                    "color",
                    "keyword",
                    "extras",
                    "color",
                    facetable=True,
                    filterable=True,
                ),
                AddedField(
                    "beds", "integer", "extras", "beds", filterable=True, sortable=True
                ),
                AddedField(
                    "moods", "keyword", "extras", "tags", many=True, filterable=True
                ),
            ),
        )
        with configured(backend, index, settings):
            backend.upsert(index, index.prepare_many(PLACES)).wait()
            assert index.get_field("kind").label == "Type"
            # body isn't searched any more: only a title matches.
            assert ids(search.query("garden")) == []
            assert ids(search.query("forest")) == ["3"]
            if backend.features.has(Feature.FACET_TERMS):
                colors = search.facet(index.field("color").terms()).execute()
                counts = {b.value: b.count for b in colors.facets["color"].buckets}
                assert counts == {"red": 2, "blue": 1}
            assert sorted(ids(search.filter(color="red"))) == ["1", "3"]
            assert sorted(ids(search.filter(beds__gte=2))) == ["1", "3"]
            assert sorted(ids(search.filter(moods="quiet"))) == ["1", "3"]
            roomy = search.filter(beds__gte=1).order_by(index.field("beds").desc())
            assert ids(roomy) == ["3", "1", "2"]
            hit = search.filter(DocumentIds(("1",))).execute().hits[0]
            assert (hit.doc.color, hit.doc.beds, hit.doc.moods) == (
                "red",
                2,
                ["quiet", "family"],
            )
            fourth = search.filter(DocumentIds(("4",))).execute().hits[0]
            assert fourth.doc.beds is None, "a value that doesn't fit is left out"

    @pytest.mark.usefixtures("changes_places")
    def test_value_groups_count_each_document_once(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Grouped values are stored with the documents: exact counts, a
        document with two values in one group counted once."""
        requires(backend, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        retreat = ValueGroup("Retreat", values=("Garden",), contains=("fireplace",))
        settings = IndexSettings(groupings={"amenities": Grouping((retreat,))})
        with configured(backend, index, settings):
            backend.upsert(index, index.prepare_many(PLACES)).wait()
            grouped = index.field("amenities_grouped")
            results = search.facet(
                grouped.terms(multi=True).select("Retreat")
            ).execute()
            assert sorted(hit.id for hit in results) == ["1", "3"]
            counts = {
                b.value: (b.count, b.selected)
                for b in results.facets["amenities_grouped"].buckets
            }
            assert counts == {"Retreat": (2, True), "wifi": (2, False)}, (
                "place 3 has a garden and a fireplace: one Retreat"
            )
            hit = search.filter(DocumentIds(("1",))).execute().hits[0]
            assert hit.doc.amenities == ["wifi", "garden"], "the raw values stay"

    def test_variants_store_a_value_for_their_own_kind_of_search(
        self, backend: BaseBackend, titled: Search[ConformanceTitledIndex]
    ) -> None:
        """A variant stores its field's value its own way: the title as one
        exact value to filter and sort by, and as words to complete as
        someone types, next to the plain title."""
        requires(backend, Feature.TEXT_MATCH)
        index = ConformanceTitledIndex
        search = titled
        exact = search.filter(index.title_exact == "Copper kettle")
        assert [hit.id for hit in exact.execute()] == ["kettle"]
        ordered = search.order_by(index.title_exact.asc()).execute()
        assert [hit.id for hit in ordered] == ["kettle", "pan", "stand"]
        hit = exact.execute().hits[0]
        assert hit.doc.title_exact == "Copper kettle"
        assert hit.doc.tag_words == ["stainless steel"]
        words = search.query(Match("steel", fields=(index.tag_words.boosted(1),)))
        assert [hit.id for hit in words.execute()] == ["kettle"]
        # A text variant reads like its field wherever it's stored, and
        # hits show it, whether sift or the engine filled it
        # (Feature.INDEXING_NATIVE_VARIANTS).
        stand = search.query(Match("stand", fields=(index.title_words.boosted(1),)))
        found = stand.execute()
        assert [hit.id for hit in found] == ["stand"]
        assert found.hits[0].doc.title_words == "Kettle stand"
        only = stand.only(index.title_words).execute().hits[0]
        assert only.doc.title_words == "Kettle stand"
        if backend.features.has(Feature.RESULTS_HIGHLIGHT):
            marked = stand.highlight(index.title_words).execute().hits[0]
            (fragment,) = marked.highlights["title_words"]
            assert "<mark>stand</mark>" in fragment.lower()
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            typed = Autocomplete("cop", fields=(index.title_typed.boosted(1),))
            found = search.query(typed).execute()
            assert sorted(hit.id for hit in found) == ["kettle", "pan"]
