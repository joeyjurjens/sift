"""Search forms whose facets pick within one element of a nested field."""

import pytest

import python_sift as sift
from django_sift.forms import FacetField, QueryField, SearchForm
from python_sift import indexing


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
    results = form.apply_to(Shirts.search()).execute()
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


class PlainShirtForm(SearchForm):
    color = FacetField(Shirts.variants.color)
    size = FacetField(Shirts.variants.size)

    class Meta:
        index = Shirts
        manageable = True
        key = "tests.shirts"


def test_two_facets_on_one_nested_field_pick_within_it_by_default():
    _form, results = run(PlainShirtForm, {"color": ["red"], "size": ["M"]})
    assert [hit.doc.name for hit in results] == ["Linen shirt"]


def test_one_facet_alone_has_nothing_to_pick_with():
    class ColorOnly(SearchForm):
        color = FacetField(Shirts.variants.color)

        class Meta:
            index = Shirts

    form = ColorOnly({"color": ["red"]})
    assert form.is_valid()
    assert form.apply_to(Shirts.search()).spec.pick_within == ()


@pytest.mark.django_db
def test_the_admin_can_let_each_facet_stand_on_its_own(
    django_capture_on_commit_callbacks,
):
    from django_sift.configuration import changes
    from django_sift.forms.managed import managed_form

    managed = managed_form(Shirts, "tests.shirts")
    assert managed is not None
    [picking] = changes.pickings(managed)
    assert (picking.field, picking.facets, picking.default) == ("variants", 2, True)
    with django_capture_on_commit_callbacks(execute=True):
        changes.save_picking(managed, {"variants": False})
    _form, results = run(PlainShirtForm, {"color": ["red"], "size": ["M"]})
    assert sorted(hit.doc.name for hit in results) == ["Cotton shirt", "Linen shirt"]
    with django_capture_on_commit_callbacks(execute=True):
        changes.save_picking(managed, {"variants": None})
    _form, results = run(PlainShirtForm, {"color": ["red"], "size": ["M"]})
    assert [hit.doc.name for hit in results] == ["Linen shirt"]


@pytest.mark.django_db
def test_the_builder_previews_the_choice_before_it_is_saved():
    from django_sift.console.editors.form_picking import PickingEditor
    from django_sift.forms.managed import managed_form, trying

    managed = managed_form(Shirts, "tests.shirts")
    assert managed is not None
    editor = PickingEditor(managed, {"picking-variants": "apart"})
    assert editor.is_valid()
    with trying(managed.key, {}, (), editor.tried()):
        _form, results = run(PlainShirtForm, {"color": ["red"], "size": ["M"]})
    assert sorted(hit.doc.name for hit in results) == ["Cotton shirt", "Linen shirt"]


@pytest.mark.django_db
def test_a_nested_field_with_two_facets_offers_a_picking_choice():
    from django_sift.configuration import changes
    from django_sift.forms.managed import managed_form

    managed = managed_form(Shirts, "tests.shirts")
    assert managed is not None
    [picking] = changes.pickings(managed)
    assert (picking.field, picking.facets, picking.chosen) == ("variants", 2, None)
    assert picking.together, "within one element unless the admin says otherwise"
    changes.save_picking(managed, {"variants": False})
    [picking] = changes.pickings(managed)
    assert picking.chosen is False and not picking.together


@pytest.mark.django_db
def test_a_picking_naming_an_unknown_field_saves_nothing():
    from django_sift.configuration import changes
    from django_sift.forms.managed import managed_form
    from django_sift.models import FormPicking

    managed = managed_form(Shirts, "tests.shirts")
    assert managed is not None
    with pytest.raises(changes.ChangeError, match="no nested field 'bogus'"):
        changes.save_picking(managed, {"variants": False, "bogus": True})
    assert not FormPicking.objects.exists()
