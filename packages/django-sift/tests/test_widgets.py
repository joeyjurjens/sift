"""Facet widgets: how a facet shows its values, chosen in code or in the
admin, each rendering the whole facet."""

import json

from django.http import HttpResponse, QueryDict
from django.template.loader import render_to_string

import pytest

import python_sift as sift
from django_sift import configuration
from django_sift.configuration import changes
from django_sift.forms import FacetField, QueryField, SearchForm
from django_sift.forms.managed import forms_for
from python_sift.backends.base.handler import backends
from python_sift.interpret import QueryFilters

pytestmark = pytest.mark.django_db


class ShopIndex(sift.Index):
    name = sift.TextField()
    in_stock = sift.BooleanField(filterable=True, facetable=True)
    colour = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "widgets_shop"


class ShopForm(SearchForm):
    q = QueryField()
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
    form.update_from(form.apply_to(ShopIndex.search()).execute())
    return form


def test_query_field_extracts_a_filter_before_matching_a_prefix():
    class Typed(SearchForm):
        q = QueryField(
            extract=QueryFilters({"available": ShopIndex.in_stock == True}),  # noqa: E712
            min_prefix_length=3,
        )

        class Meta:
            index = ShopIndex

    for text, expected in (
        ("available ket", ["1"]),
        ("available ke", []),
        ("available lamp", []),
    ):
        form = Typed({"q": text})
        assert form.is_valid()
        assert form["q"].value() == text
        assert [
            hit.id for hit in form.apply_to(ShopIndex.search()).execute()
        ] == expected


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
    assert ticked.apply_to(ShopIndex.search()).execute().total == 2


def test_a_dropdown_offers_any_value_and_picks_one():
    form = run({"colour_list": "red"})
    assert 'value="">Any</option>' in str(form["colour_list"])
    assert form.apply_to(ShopIndex.search()).execute().total == 2
    assert form.describe()["colour_list"]["widget"] == "dropdown"


def test_colours_and_images_show_beside_a_real_checkbox():
    changes.save_looks(ShopIndex, "colour", "colour", {"red": "#dc2626"})
    changes.save_looks(ShopIndex, "colour", "image", {"blue": "/static/blue.svg"})
    configuration.loader.invalidate()
    form = run()
    assert form.fields["colour"].widget.name == "checkboxes"
    html = str(form["colour"].as_field_group())
    assert 'type="checkbox"' in html and "--sift-colour: #dc2626" in html
    assert 'src="/static/blue.svg"' in html
    dropdown = str(form["colour_list"].as_field_group())
    assert "--sift-colour" not in dropdown, "options can't hold a dot"


def test_the_admin_picks_a_widget_that_fits():
    managed = next(f for f in forms_for(ShopIndex) if f.key == "widgets-shop")
    with pytest.raises(changes.ChangeError, match="can't show as toggle"):
        changes.save_entry(managed, "colour", changes.EntryValues(widget="toggle"))
    with pytest.raises(changes.ChangeError, match="no widget 'carousel'"):
        changes.save_entry(managed, "colour", changes.EntryValues(widget="carousel"))
    changes.save_entry(managed, "in_stock", changes.EntryValues(widget="checkboxes"))
    configuration.loader.invalidate()
    assert run().fields["in_stock"].widget.name == "checkboxes"


def test_an_image_must_be_an_address():
    with pytest.raises(changes.ChangeError, match="Enter a valid URL"):
        changes.save_looks(ShopIndex, "colour", "image", {"red": "javascript:x"})


def test_active_filters_are_buttons_that_drop_them():
    changes.save_looks(ShopIndex, "in_stock", "label", {"True": "In stock"})
    configuration.loader.invalidate()
    data = QueryDict("q=pan&colour=red&colour=blue&in_stock=True&page=3")
    form = ShopForm(data)
    chips = {(chip.field, chip.label): chip for chip in form.selected()}
    assert set(chips) == {
        ("Colour", "red"),
        ("Colour", "blue"),
        ("In stock", "In stock"),
    }
    red = chips[("Colour", "red")]
    assert red.remove == "colour=red"
    assert red.params == "?q=pan&colour=blue&in_stock=True"
    assert form.clear_filters() == "?q=pan"
    html = render_to_string("sift/selected.html", {"form": form})
    assert 'name="sift_remove" value="colour=red"' in html
    assert 'value="*"' in html and "<a " not in html, "no links for crawlers"


@pytest.mark.parametrize(
    ("remove", "left"),
    [
        ("colour=red", "q=pan&colour=blue&in_stock=True"),
        ("in_stock", "q=pan&colour=red&colour=blue"),
        ("*", "q=pan"),
    ],
)
def test_a_remove_button_drops_what_it_names(remove, left):
    data = QueryDict(
        f"q=pan&colour=red&colour=blue&in_stock=True&page=3&colour_list=&sift_remove={remove}"
    )
    form = ShopForm(data)
    assert form.removed and form.query().urlencode() == left
    assert form.is_valid()


def test_too_many_filters_at_once_are_refused():
    """Each facet caps its own values; the form caps them all together."""

    class Small(ShopForm):
        class Meta(ShopForm.Meta):
            max_filters = 3
            manageable = False

    form = Small(QueryDict("q=pan&colour=a&colour=b&colour=c&in_stock=True"))
    assert not form.is_valid()
    assert "Too many filters at once (4); at most 3." in str(form.errors)
    assert "colour" not in form.search_values(), "the search runs without them"


def test_views_redirect_after_a_removal_and_ask_not_to_index_filters(rf):
    from django_sift.views import SearchJsonView

    class View(SearchJsonView):
        form_class = ShopForm
        document_fields = ("name",)

    view = View.as_view()
    response = view(
        rf.get("/s", {"colour": ["red", "blue"], "sift_remove": "colour=red"})
    )
    assert response.status_code == 302 and response["Location"] == "/s?colour=blue"
    filtered = view(rf.get("/s", {"colour": "red"}))
    assert filtered["X-Robots-Tag"] == "noindex"
    assert isinstance(filtered, HttpResponse)
    data = json.loads(filtered.content)
    assert data["selected"][0]["remove"] == "colour=red"
    assert data["clear"] == {"remove": "*", "params": "?"}
    assert "X-Robots-Tag" not in view(rf.get("/s", {"q": "pan"}))


def test_a_look_source_works_colours_out_and_hand_set_ones_win():
    changes.save_look_sources(ShopIndex, "colour", ["colour_names"])
    changes.save_looks(ShopIndex, "colour", "colour", {"red": "#aa0000"})
    configuration.loader.invalidate()
    html = str(run()["colour"].as_field_group())
    assert "--sift-colour: #aa0000" in html, "set by hand"
    assert "--sift-colour: #0000ff" in html, "CSS blue, worked out"
    with pytest.raises(changes.ChangeError, match="no look source 'flags'"):
        changes.save_look_sources(ShopIndex, "colour", ["flags"])
    changes.save_look_sources(ShopIndex, "colour", [])
    configuration.loader.invalidate()
    assert "#0000ff" not in str(run()["colour"].as_field_group())


def test_rating_buckets_show_as_stars():
    from python_sift import params

    class Rated(sift.Index):
        rating = sift.IntegerField(filterable=True, facetable=True)

        class Meta:
            name = "widgets_rated"

    class RatedForm(SearchForm):
        rating = FacetField(
            param=params.Buckets(
                Rated.rating, [params.Band("4 stars & up", 4), params.Band("2 & up", 2)]
            ),
            widget="stars",
        )

        class Meta:
            index = Rated

    backend = backends["default"]
    backend.setup(Rated)
    backend.upsert(
        Rated, [Rated.prepare({"id": str(n), "rating": n}) for n in (5, 4, 2)]
    ).wait()
    form = RatedForm({})
    form.is_valid()
    form.update_from(form.apply_to(Rated.search()).execute())
    html = str(form["rating"].as_field_group())
    assert html.count("sift-star-on") == 6, "4 stars, then 2"
    assert "4 stars &amp; up</span>" in html, "each box is named in words"
    assert "& up</span> (2)" in html
    from django_sift.widgets import Stars

    keyword = ShopIndex.get_field("colour")
    assert not Stars.fits(keyword, bucketed=False)
    backend.clear(Rated).wait()


def test_widget_options_are_checked_in_code():
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="no option columns"):
        FacetField(ShopIndex.colour, widget_options={"columns": 2})
    with pytest.raises(ImproperlyConfigured, match="visible"):
        FacetField(ShopIndex.colour, widget_options={"visible": 0})
    with pytest.raises(ImproperlyConfigured, match="toggle has no options"):
        FacetField(ShopIndex.in_stock, widget_options={"visible": 2})


def test_values_past_visible_sit_behind_show_more_open_when_ticked():
    class ShortForm(SearchForm):
        colour = FacetField(ShopIndex.colour, widget_options={"visible": 1})

        class Meta:
            index = ShopIndex

    form = ShortForm({})
    form.is_valid()
    form.update_from(form.apply_to(ShopIndex.search()).execute())
    html = str(form["colour"].as_field_group())
    assert "<summary>Show 1 more</summary>" in html and "<details " in html
    assert '<details class="sift-facet-more" open>' not in html
    ticked = ShortForm({"colour": ["blue"]})
    ticked.is_valid()
    ticked.update_from(ticked.apply_to(ShopIndex.search()).execute())
    assert '<details class="sift-facet-more" open>' in str(
        ticked["colour"].as_field_group()
    )


def test_a_search_box_when_the_list_is_cut_short():
    class CutForm(SearchForm):
        colour = FacetField(ShopIndex.colour, size=1)
        never = FacetField(ShopIndex.colour, size=1, widget_options={"search": "never"})
        always = FacetField(ShopIndex.colour, widget_options={"search": "always"})
        colour_list = FacetField(ShopIndex.colour, size=1, widget="dropdown")

        class Meta:
            index = ShopIndex

    form = CutForm({})
    form.is_valid()
    form.update_from(form.apply_to(ShopIndex.search()).execute())
    assert "data-sift-facet-search" in str(form["colour"].as_field_group())
    assert "data-sift-facet-search" not in str(form["never"].as_field_group())
    assert "data-sift-facet-search" in str(form["always"].as_field_group())
    assert "data-sift-facet-search" not in str(form["colour_list"].as_field_group())
    described = form.describe()
    assert described["colour"]["searchable"] is True
    assert described["never"]["options"] == {"visible": None, "search": "never"}


def test_the_admin_sets_widget_options():
    managed = next(f for f in forms_for(ShopIndex) if f.key == "widgets-shop")
    with pytest.raises(changes.ChangeError, match="no option columns"):
        changes.save_entry(
            managed, "colour", changes.EntryValues(widget_options={"columns": 3})
        )
    with pytest.raises(changes.ChangeError, match="in_stock's widget has no options"):
        changes.save_entry(
            managed, "in_stock", changes.EntryValues(widget_options={"visible": 3})
        )
    changes.save_entry(
        managed,
        "colour",
        changes.EntryValues(widget_options={"visible": "1", "search": "always"}),
    )
    configuration.loader.invalidate()
    widget = run().fields["colour"].widget
    assert (widget.visible, widget.search) == (1, "always")
    # Options the widget no longer takes are left out, not an error.
    changes.save_entry(managed, "colour", changes.EntryValues(widget="dropdown"))
    from django_sift.models import FormSetting

    FormSetting.objects.filter(name="colour").update(widget_options={"visible": 1})
    configuration.loader.invalidate()
    assert run().fields["colour"].widget.name == "dropdown"


def test_stars_out_of_another_number():
    from python_sift import params

    rating = sift.IntegerField(filterable=True, facetable=True)
    rating.name = "rating"
    field = FacetField(
        param=params.Buckets(rating, [params.Band("Any", 0)]),
        widget="stars",
        widget_options={"out_of": 10},
    )
    assert field.widget.out_of == 10
    assert field.widget.configured == {"out_of": 10}


def test_facets_without_values_are_left_out_unless_ticked():
    form = run({"q": "nothing matches this"})
    assert str(form["colour"].as_field_group()).strip() == ""
    colour = form.fields["colour"]
    assert isinstance(colour, FacetField) and colour.shown is False
    ticked = run({"q": "nothing matches this", "colour": ["red"]})
    assert "<legend>Colour</legend>" in str(ticked["colour"].as_field_group())


def test_a_facet_can_show_even_when_empty():
    class Always(SearchForm):
        colour = FacetField(ShopIndex.colour, hide_empty=False)

        class Meta:
            index = ShopIndex

    form = Always({"colour": []})
    form.is_valid()
    form.update_from(form.apply_to(ShopIndex.search().query("nothing")).execute())
    assert "No values here." in str(form["colour"].as_field_group())


def test_symbols_show_before_labels_in_checkboxes_and_dropdowns():
    changes.save_looks(ShopIndex, "colour", "symbol", {"red": "⭐"})
    configuration.loader.invalidate()
    form = run()
    assert 'class="sift-facet-symbol" aria-hidden="true">⭐' in str(
        form["colour"].as_field_group()
    )
    assert ">⭐ red (2)</option>" in str(form["colour_list"].as_field_group())
