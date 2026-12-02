"""Value groups: raw values ("navy", "sky blue") as one facet value
("Blue"), set in the admin or by an assistant, grouped when indexing."""

import json
from typing import Any

from django.test import Client

import pytest

from django_sift import changes, configuration, mcp_tools
from django_sift.forms import FacetField
from django_sift.managed_forms import default_form
from django_sift.models import FieldSetting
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
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="category", groups=groups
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


def test_configured_pages_offer_the_groups_with_swatches(articles, client: Client):
    group()
    changes.save_display(ArticleIndex, "category", {"Blue": ("Blues", "#2563eb")})
    reload()
    indexing.update(ArticleIndex)
    field = default_form(ArticleIndex)().fields["category"]
    assert isinstance(field, FacetField)
    assert field.param.field.name == "category_grouped"
    page = client.get("/configured/", {"category": "Blue"}).content.decode()
    assert 'value="Blue"' in page and "checked" in page and "Blues" in page
    assert 'data-swatch="#2563eb"' in page and "--sift-swatch: #2563eb" in page
    assert "Five" not in page, "filtered to the group"
    data = client.get("/configured.json", {"category": "Blue"}).json()
    assert data["total"] == 2
    blue = next(item for item in data["facets"]["category"] if item["value"] == "Blue")
    assert blue["swatch"] == "#2563eb" and blue["selected"]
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
    assert FieldSetting.objects.get(field_name="category").groups == COLOURS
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
    changes.save_display(ArticleIndex, "category", {"Blue": ("", "#2563eb")})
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
        {"label": "Blue", "count": 2, "values": 2, "group": True, "swatch": "#2563eb"},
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
    assert by_label["Blue"]["swatch"] == "#2563eb"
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
    assert not FieldSetting.objects.exists(), "trying doesn't save"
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


def test_value_display_is_kept_apart_from_groups(articles, admin_client: Client):
    """Colours that come with suggested groups land in how values look,
    without undoing one chosen by hand; the groups keep only their rules."""
    changes.save_display(ArticleIndex, "category", {"Red": ("", "#ff0000")})
    suggested = [
        {**COLOURS[0], "swatch": "#2563eb"},
        {**COLOURS[1], "swatch": "#dc2626"},
    ]
    admin_client.post(
        FIELDS + "category/", field_data("category", groups=json.dumps(suggested))
    )
    assert FieldSetting.objects.get(field_name="category").groups == COLOURS
    reload()
    assert configuration.value_display("testapp.article", "category") == {
        "Blue": ("", "#2563eb"),
        "Red": ("", "#ff0000"),
    }


def test_the_field_page_sets_how_values_look(articles, admin_client: Client):
    indexing.update(ArticleIndex)
    group()
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "How values look" in page and "display-TOTAL_FORMS" in page
    rows = ["Blue", "Red", "green", "blueberry"]
    for value in rows:
        assert f'value="{value}"' in page
    data = field_data("category")
    data.update(
        {
            "display-TOTAL_FORMS": str(len(rows) + 1),
            "display-INITIAL_FORMS": str(len(rows)),
            **{f"display-{i}-value": value for i, value in enumerate(rows)},
            "display-0-coloured": "on",
            "display-0-swatch": "#2563EB",
            "display-2-label": "Green",
            "display-1-swatch": "#888888",  # no colour: the box isn't ticked
            f"display-{len(rows)}-value": "teal",
            f"display-{len(rows)}-label": "Teal",
        }
    )
    response = admin_client.post(FIELDS + "category/", data)
    assert response.status_code == 302
    reload()
    assert configuration.value_display("testapp.article", "category") == {
        "Blue": ("", "#2563eb"),
        "green": ("Green", ""),
        "teal": ("Teal", ""),
    }
    data["display-0-swatch"] = "blue"
    page = admin_client.post(FIELDS + "category/", data).content.decode()
    assert "A colour like #1e40af." in page


def test_the_assistant_sets_how_values_look(articles):
    shown = mcp_tools.set_value_display(
        "testapp.article",
        "category",
        [{"value": "red", "label": "Red", "swatch": "#DC2626"}],
    )
    assert shown["values"] == [{"value": "red", "label": "Red", "swatch": "#dc2626"}]
    mcp_tools.set_value_display(
        "testapp.article", "category", [{"value": "green", "swatch": "#16a34a"}]
    )
    assert len(configuration.value_display("testapp.article", "category")) == 2
    with pytest.raises(Exception, match="a colour is like"):
        mcp_tools.set_value_display(
            "testapp.article", "category", [{"value": "x", "swatch": "blue"}]
        )
    with pytest.raises(Exception, match="keyword field"):
        mcp_tools.set_value_display(
            "testapp.article", "views", [{"value": "1", "label": "One"}]
        )
