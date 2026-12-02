"""Facet widgets: how a facet shows its values, chosen in code or in the
admin, each rendering the whole facet."""

import pytest

import sift
from django_sift import changes, configuration, managed_forms
from django_sift.forms import FacetField, SearchForm
from sift.backends.handler import backends

pytestmark = pytest.mark.django_db


class ShopIndex(sift.Index):
    name = sift.TextField()
    in_stock = sift.BooleanField(filterable=True, facetable=True)
    colour = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "widgets_shop"


class ShopForm(SearchForm):
    in_stock = FacetField(ShopIndex.in_stock)
    colour = FacetField(ShopIndex.colour)
    colour_list = FacetField(ShopIndex.colour, widget="dropdown")

    class Meta:
        index = ShopIndex
        manageable = True
        key = "widgets-shop"


@pytest.fixture(autouse=True)
def documents():
    backend = backends["default"]
    backend.setup(ShopIndex)
    rows = [
        {"id": "1", "name": "Kettle", "in_stock": True, "colour": "red"},
        {"id": "2", "name": "Pan", "in_stock": True, "colour": "blue"},
        {"id": "3", "name": "Lamp", "in_stock": False, "colour": "red"},
    ]
    backend.upsert(ShopIndex, [ShopIndex.prepare(row) for row in rows]).wait()
    yield
    backend.clear(ShopIndex).wait()
    configuration.loader.invalidate()


def run(data=None) -> ShopForm:
    form = ShopForm(data or {})
    assert form.is_valid()
    form.update_from(form.get_search(ShopIndex.search()).execute())
    return form


def test_yes_no_facets_are_one_checkbox_named_by_the_field():
    form = run()
    field = form.fields["in_stock"]
    assert isinstance(field, FacetField) and field.widget.name == "toggle"
    assert field.choices == [("True", "Yes (2)")]
    html = str(form["in_stock"].as_field_group())
    assert "<legend>In stock</legend>" in html and "False" not in html
    changes.save_looks(ShopIndex, "in_stock", "label", {"True": "Available now"})
    configuration.loader.invalidate()
    assert "Available now (2)" in str(run()["in_stock"].as_field_group())
    ticked = run({"in_stock": ["True"]})
    assert ticked.get_search(ShopIndex.search()).execute().total == 2


def test_a_dropdown_offers_any_value_and_picks_one():
    form = run({"colour_list": "red"})
    assert 'value="">Any</option>' in str(form["colour_list"])
    assert form.get_search(ShopIndex.search()).execute().total == 2
    assert form.describe()["colour_list"]["widget"] == "dropdown"


def test_values_with_colours_show_as_swatches_unless_the_page_says_otherwise():
    changes.save_looks(ShopIndex, "colour", "colour", {"red": "#dc2626"})
    configuration.loader.invalidate()
    form = run()
    assert form.fields["colour"].widget.name == "swatches"
    assert 'data-swatch="#dc2626"' in str(form["colour"].as_field_group())
    assert form.fields["colour_list"].widget.name == "dropdown", "chosen in code"


def test_the_admin_picks_a_widget_that_fits():
    managed = next(
        f for f in managed_forms.forms_for(ShopIndex) if f.key == "widgets-shop"
    )
    with pytest.raises(changes.ChangeError, match="can't show as toggle"):
        changes.save_entry(managed, "colour", changes.EntryValues(widget="toggle"))
    with pytest.raises(changes.ChangeError, match="no widget 'stars'"):
        changes.save_entry(managed, "colour", changes.EntryValues(widget="stars"))
    changes.save_entry(managed, "in_stock", changes.EntryValues(widget="checkboxes"))
    configuration.loader.invalidate()
    assert run().fields["in_stock"].widget.name == "checkboxes"


def test_values_with_images_show_them():
    changes.save_looks(ShopIndex, "colour", "image", {"red": "/static/red.svg"})
    configuration.loader.invalidate()
    form = run()
    assert form.fields["colour"].widget.name == "images"
    html = str(form["colour"].as_field_group())
    assert 'src="/static/red.svg"' in html
    with pytest.raises(changes.ChangeError, match="Enter a valid URL"):
        changes.save_looks(ShopIndex, "colour", "image", {"red": "javascript:x"})
