"""Value groups: raw values ("navy", "sky blue") as one facet value
("Blue"), set in the admin or by an assistant, grouped when indexing."""

import json
from typing import Any

from django.test import Client

import pytest

from django_sift import changes, configuration, mcp_tools
from django_sift.forms import FacetField
from django_sift.managed_forms import default_form
from django_sift.models import FieldConfig
from sift import indexing
from tests.test_field_configuration import API, FIELDS, field_data, reload
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

COLOURS: list[Any] = [
    {"label": "Blue", "values": ["Navy"], "contains": ["blue"]},
    {"label": "Red", "values": [], "contains": ["red"]},
]


@pytest.fixture(autouse=True)
def reset():
    yield
    configuration.loader.invalidate()


@pytest.fixture
def articles(settings) -> None:
    settings.SEARCH_INDEXING = {"mode": "off"}
    for title, category in [
        ("One", "navy"),
        ("Two", "Sky blue"),
        ("Three", "red"),
        ("Four", "RED"),
        ("Five", "green"),
        ("Six", "blueberry"),
    ]:
        Article.objects.create(title=title, category=category, views=1)


def group(groups=COLOURS) -> None:
    FieldConfig.objects.create(
        index_name="testapp.article", name="category", groups=groups
    )
    reload()


def test_groups_are_stored_with_the_documents(articles):
    group()
    indexing.update(ArticleIndex)
    assert ArticleIndex.get_field("category_grouped").grouped_from == "category"
    grouped = ArticleIndex.field("category_grouped")
    results = (
        ArticleIndex.search().facet(grouped.terms(multi=True).select("Blue")).execute()
    )
    assert sorted(hit.doc.title for hit in results) == ["One", "Two"]
    counts = {b.value: b.count for b in results.facets["category_grouped"].buckets}
    assert counts == {"Blue": 2, "Red": 2, "green": 1, "blueberry": 1}, (
        "red and RED are one Red; blueberry isn't blue; green stays itself"
    )


def test_configured_pages_offer_the_groups_with_their_colours(articles, client: Client):
    group()
    changes.save_looks(ArticleIndex, "category", "label", {"Blue": "Blues"})
    changes.save_looks(ArticleIndex, "category", "colour", {"Blue": "#2563eb"})
    reload()
    indexing.update(ArticleIndex)
    field = default_form(ArticleIndex)().fields["category"]
    assert isinstance(field, FacetField)
    assert field.param.field.name == "category_grouped"
    page = client.get("/configured/", {"category": "Blue"}).content.decode()
    assert 'value="Blue"' in page and "checked" in page and "Blues" in page
    assert "--sift-colour: #2563eb" in page, "a dot beside the checkbox"
    assert "Five" not in page, "filtered to the group"
    data = client.get("/configured.json", {"category": "Blue"}).json()
    assert data["total"] == 2
    blue = next(item for item in data["facets"]["category"] if item["value"] == "Blue")
    assert blue["colour"] == "#2563eb" and blue["selected"]
    assert blue["label"].startswith("Blues"), "the label from how values look"


def test_groups_are_checked():
    category = ArticleIndex.get_field("category")
    assert changes.checked_groups(
        ArticleIndex, category, [{"label": " Blue ", "values": [" navy ", ""]}]
    ) == [{"label": "Blue", "values": [" navy "], "contains": []}]
    with pytest.raises(changes.ChangeError, match="same label"):
        changes.checked_groups(ArticleIndex, category, [{"label": "A"}, {"label": "a"}])
    with pytest.raises(changes.ChangeError, match="keyword field"):
        changes.checked_groups(ArticleIndex, ArticleIndex.get_field("views"), COLOURS)


def test_the_field_page_saves_groups_and_a_rebuild_is_due(admin_client: Client):
    configuration.record_applied(ArticleIndex, "default")
    admin_client.post(
        FIELDS + "category/", field_data("category", groups=json.dumps(COLOURS))
    )
    assert FieldConfig.objects.get(name="category").groups == COLOURS
    reload()
    assert "category_grouped: added" in configuration.pending_changes(
        ArticleIndex, "default"
    )
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert 'class="sift-value-groups"' in page and "value-groups.js" in page


def test_the_editor_shows_each_value_its_group_and_the_facet(
    articles, admin_client: Client
):
    indexing.update(ArticleIndex)
    changes.save_looks(ArticleIndex, "category", "colour", {"Blue": "#2563eb"})
    reload()
    data = admin_client.get(
        API + "groups/", {"field": "category", "groups": json.dumps(COLOURS)}
    ).json()
    landed = {row["value"]: row["group"] for row in data["values"]}
    assert landed == {
        "navy": "Blue",
        "Sky blue": "Blue",
        "red": "Red",
        "RED": "Red",
        "green": None,
        "blueberry": None,
    }
    assert data["facet"][:2] == [
        {"label": "Blue", "count": 2, "values": 2, "group": True, "colour": "#2563eb"},
        {"label": "Red", "count": 2, "values": 2, "group": True},
    ]
    assert (data["ungrouped"], data["exact"], data["source"]) == (2, True, "index")


def test_suggestions_find_colour_families_and_spellings(articles, admin_client: Client):
    indexing.update(ArticleIndex)
    groups = admin_client.get(
        API + "groups/", {"field": "category", "suggest": "1"}
    ).json()["groups"]
    by_label = {item["label"]: item for item in groups}
    assert by_label["Blue"]["contains"] == ["blue", "navy"]
    assert by_label["Blue"]["colour"] == "#2563eb"
    assert by_label["Red"]["contains"] == ["red"]
    assert by_label["Green"]["contains"] == ["green"]
    assert "blueberry" not in json.dumps(by_label["Blue"]), "whole words only"


def test_spelling_variants_group_under_the_commonest(settings, admin_client: Client):
    settings.SEARCH_INDEXING = {"mode": "off"}
    for category in ["X-L", "XL", "xl", "xl", "Small"]:
        Article.objects.create(title=category, category=category, views=1)
    indexing.update(ArticleIndex)
    groups = admin_client.get(
        API + "groups/", {"field": "category", "suggest": "1"}
    ).json()["groups"]
    assert groups == [{"label": "xl", "values": ["xl", "X-L", "XL"], "contains": []}]


def test_the_assistant_lists_values_and_groups_them(articles):
    indexing.update(ArticleIndex)
    tried = mcp_tools.list_values(
        "testapp.article", "category", groups=[{"label": "Warm", "contains": ["red"]}]
    )
    assert {row["value"] for row in tried["values"] if row["group"] == "Warm"} == {
        "red",
        "RED",
    }
    assert not FieldConfig.objects.exists(), "trying doesn't save"
    changed = mcp_tools.configure_field("testapp.article", "category", groups=COLOURS)
    assert changed["field"]["groups"] == COLOURS
    assert mcp_tools.list_values("testapp.article", "category")["ungrouped"] == 2


def test_older_recorded_schemas_need_no_rebuild_for_new_signature_keys():
    from django_sift.models import AppliedSchema

    configuration.record_applied(ArticleIndex, "default")
    applied = AppliedSchema.objects.get(index_name="testapp.article", backend="default")
    for entry in applied.signature.values():
        entry.pop("grouping")  # as recorded before groups existed
    applied.save()
    assert configuration.pending_changes(ArticleIndex, "default") == []


def test_suggested_colours_go_to_the_colour_look(articles, admin_client: Client):
    """Colours that come with suggested groups become the groups' colours,
    without undoing one chosen by hand; the groups keep only their rules."""
    changes.save_looks(ArticleIndex, "category", "colour", {"Red": "#ff0000"})
    suggested = [
        {**COLOURS[0], "colour": "#2563eb"},
        {**COLOURS[1], "colour": "#dc2626"},
    ]
    admin_client.post(
        FIELDS + "category/", field_data("category", groups=json.dumps(suggested))
    )
    assert FieldConfig.objects.get(name="category").groups == COLOURS
    reload()
    assert configuration.value_looks("testapp.article", "category") == {
        "colour": {"Blue": "#2563eb", "Red": "#ff0000"}
    }


def test_the_field_page_sets_how_values_look(articles, admin_client: Client):
    indexing.update(ArticleIndex)
    group()
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "How values look" in page and "display-TOTAL_FORMS" in page
    assert "Image" in page, "a column per kind of look"
    rows = ["Blue", "Red", "green", "blueberry"]
    for value in rows:
        assert f'value="{value}"' in page
    data = field_data("category")
    data.update(
        {
            "display-TOTAL_FORMS": str(len(rows) + 1),
            "display-INITIAL_FORMS": str(len(rows)),
            **{f"display-{i}-value": value for i, value in enumerate(rows)},
            "display-0-has_colour": "on",
            "display-0-colour": "#2563EB",
            "display-2-label": "Green",
            "display-1-colour": "#888888",  # no colour: the box isn't ticked
            "display-3-image": "/static/berry.svg",
            f"display-{len(rows)}-value": "teal",
            f"display-{len(rows)}-label": "Teal",
        }
    )
    response = admin_client.post(FIELDS + "category/", data)
    assert response.status_code == 302
    reload()
    assert configuration.value_looks("testapp.article", "category") == {
        "colour": {"Blue": "#2563eb"},
        "label": {"green": "Green", "teal": "Teal"},
        "image": {"blueberry": "/static/berry.svg"},
    }
    data["display-0-colour"] = "blue"
    page = admin_client.post(FIELDS + "category/", data).content.decode()
    assert "A colour like #1e40af." in page


def test_the_assistant_sets_how_values_look(articles):
    shown = mcp_tools.set_value_looks(
        "testapp.article",
        "category",
        [{"value": "red", "label": "Red", "colour": "#DC2626"}],
    )
    assert shown["values"] == [{"value": "red", "label": "Red", "colour": "#dc2626"}]
    mcp_tools.set_value_looks(
        "testapp.article", "category", [{"value": "green", "colour": "#16a34a"}]
    )
    looks = configuration.value_looks("testapp.article", "category")
    assert looks["colour"] == {"red": "#dc2626", "green": "#16a34a"}
    assert looks["label"] == {"red": "Red"}, "kinds not given stay"
    with pytest.raises(Exception, match="A colour like"):
        mcp_tools.set_value_looks(
            "testapp.article", "category", [{"value": "x", "colour": "blue"}]
        )
    with pytest.raises(Exception, match="can have looks"):
        mcp_tools.set_value_looks(
            "testapp.article", "body", [{"value": "1", "label": "One"}]
        )


def test_the_field_page_turns_look_sources_on(articles, admin_client: Client):
    indexing.update(ArticleIndex)
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "Colours from colour names" in page
    data = field_data("category")
    data.update(
        {
            "display-TOTAL_FORMS": "1",
            "display-INITIAL_FORMS": "0",
            "looks-sources": ["colour_names"],
        }
    )
    assert admin_client.post(FIELDS + "category/", data).status_code == 302
    reload()
    assert configuration.look_sources("testapp.article", "category") == ["colour_names"]
    shown = mcp_tools.set_value_looks("testapp.article", "category", sources=[])
    assert shown["sources"] == []


def test_source_cards_show_what_each_gives_this_fields_values(
    articles, admin_client: Client
):
    Article.objects.create(title="Seven", category="nl", views=1)
    indexing.update(ArticleIndex)
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "1. Worked out for every value" in page
    assert "Flags from country codes" in page and "🇳🇱" in page
    assert "As visitors see it" in page and "<legend>Category</legend>" in page


def test_the_looks_preview_shows_unsaved_looks_with_the_facets_widget(
    articles, admin_client: Client
):
    Article.objects.create(title="Seven", category="nl", views=1)
    indexing.update(ArticleIndex)
    data = field_data("category")
    data.update(
        {
            "display-TOTAL_FORMS": "1",
            "display-INITIAL_FORMS": "0",
            "display-0-value": "red",
            "display-0-label": "Rood",
            "looks-sources": ["country_flags"],
        }
    )
    preview = admin_client.post(FIELDS + "category/looks/", data).content.decode()
    assert "Rood" in preview, "the unsaved label"
    assert 'class="sift-facet-symbol" aria-hidden="true">🇳🇱' in preview
    assert not configuration.look_sources("testapp.article", "category")
    bad = {**data, "display-0-colour": "blue", "display-0-has_colour": "on"}
    assert (
        "Fix the marked values"
        in admin_client.post(FIELDS + "category/looks/", bad).content.decode()
    )
