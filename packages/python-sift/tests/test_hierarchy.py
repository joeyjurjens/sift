import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.schema import dimensions


class Catalogue(sift.Index):
    sections = sift.HierarchyField(source="paths")

    class Meta:
        name = "hierarchy"


def test_paths_are_canonical_and_unique():
    doc = Catalogue.prepare({"id": 1, "paths": ["A / B", "A/B/C", "A/B"]})
    assert doc.data["sections"] == ["A", "A/B", "A/B/C"]
    assert Catalogue.prepare({"id": 2, "paths": None}).data["sections"] == []
    with pytest.raises(sift.DocumentError):
        Catalogue.prepare({"id": 3, "paths": "A//B"})


def test_tree_refuses_to_hide_missing_branches():
    indexing.update(Catalogue, [{"id": 1, "paths": "A/B/C"}])
    sections = Catalogue.sections
    short = Catalogue.search().facet(sections.hierarchy(size=2)).execute()
    with pytest.raises(sift.UnsupportedFeature, match="complete hierarchy"):
        sections.tree(short)
    full = Catalogue.search().facet(sections.hierarchy(size=3)).execute()
    assert sections.tree(full)[0].children[0].children[0].path == "A/B/C"


def test_nested_hierarchies_are_refused_at_declaration():
    class Variant(sift.Object):
        sections = sift.HierarchyField()

    with pytest.raises(sift.ConfigurationError, match="outside NestedField"):
        sift.NestedField(Variant)


def test_tree_reads_counts_for_the_chosen_store():
    class Stores:
        def keys(self):
            return ["north", "south"]

        def default_key(self):
            return None

        def varying_fields(self, cls):
            return ()

        def value(self, obj, name, key):
            return obj[name][key]

    class Local(sift.Index):
        categories = sift.HierarchyField(per="store")

        class Meta:
            name = "local_catalogue"

    dimensions.register("store", Stores())
    try:
        indexing.update(
            Local, [{"id": 1, "categories": {"north": "Home/Books", "south": "Sale"}}]
        )
        selected = (
            Local.search().for_keys(store="north").facet(Local.categories.hierarchy())
        )
        assert Local.categories.tree(selected.execute())[0].path == "Home"
    finally:
        dimensions.register("store", None)
