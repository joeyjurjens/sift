"""Search forms whose facets pick within one element of a nested field."""

import pytest

import sift
from django_sift.forms import FacetField, QueryField, SearchForm
from sift import indexing


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)


class Shirts(sift.Index):
    name = sift.TextField(searchable=True)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "nested_forms_shirts"

    @classmethod
    def get_documents(cls):
        return [
            {
                "id": 1,
                "name": "Linen shirt",
                "variants": [
                    {"color": "red", "size": "M"},
                    {"color": "blue", "size": "S"},
                ],
            },
            {
                "id": 2,
                "name": "Cotton shirt",
                "variants": [
                    {"color": "red", "size": "S"},
                    {"color": "blue", "size": "M"},
                ],
            },
        ]


class ShirtForm(SearchForm):
    q = QueryField(required=False)
    color = FacetField(Shirts.variants.color)
    size = FacetField(Shirts.variants.size)

    class Meta:
        index = Shirts
        pick_within = ["variants"]


@pytest.fixture(autouse=True)
def shirts():
    indexing.rebuild(Shirts)
    yield
    indexing.clear(Shirts)


def run(form_class, data):
    form = form_class(data)
    assert form.is_valid()
    results = form.get_search(Shirts.search()).execute()
    form.update_from(results)
    return form, results


def test_facets_pick_within_one_variant():
    _form, results = run(ShirtForm, {"color": ["red"], "size": ["M"]})
    assert [hit.doc.name for hit in results] == ["Linen shirt"]
    assert [(v.color, v.size) for v in results.hits[0].matched["variants"]] == [
        ("red", "M")
    ]


def test_without_it_each_facet_is_a_filter_of_its_own():
    class Loose(ShirtForm):
        class Meta(ShirtForm.Meta):
            pick_within = []

    _form, results = run(Loose, {"color": ["red"], "size": ["M"]})
    assert sorted(hit.doc.name for hit in results) == ["Cotton shirt", "Linen shirt"]


def test_counts_follow_the_variant():
    form, _results = run(ShirtForm, {"size": ["M"]})
    html = str(form["color"].as_field_group())
    # With "M" ticked: one shirt has a red M, one a blue M.
    assert "red (1)" in html and "blue (1)" in html
