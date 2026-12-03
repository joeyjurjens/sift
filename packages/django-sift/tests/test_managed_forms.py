"""Managed search forms: code decides the entries, the admin adjusts them on
top (hide, relabel, reorder, resize, buckets, grouped values, added
facets), and the code stays the default for whatever the admin leaves."""

import re
from typing import Any

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

import pytest

from django_sift import changes, configuration, managed_forms, mcp_tools
from django_sift.admin.form_editor import FormEditor
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm
from django_sift.models import FieldConfig, FormSetting
from sift import indexing, params
from tests.testapp.forms import ManagedArticleForm
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

FORMS = "/admin/django_sift/searchindex/testapp.article/forms/"
MANAGED = FORMS + "testapp.articles/"


@pytest.fixture(autouse=True)
def reset():
    yield
    configuration.loader.invalidate()


@pytest.fixture
def articles(settings) -> None:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(
        title="Django search", category="dev", tags="python", views=500
    )
    Article.objects.create(
        title="Search engines", category="dev", tags="search", views=50
    )
    Article.objects.create(
        title="Search for food", category="food", tags="food", views=150
    )
    indexing.update(ArticleIndex)


def managed(key: str = "testapp.articles") -> managed_forms.ManagedForm:
    found = managed_forms.get(ArticleIndex, key)
    assert found is not None
    return found


def setting(name: str, form: str = "testapp.articles", **values: Any) -> None:
    FormSetting.objects.create(form=form, name=name, **values)
    configuration.loader.invalidate()


def form_page_data(key: str = "testapp.articles", **changed: Any) -> dict[str, Any]:
    """The Search forms tab's form as the page submits it, with ``changed``
    applied (prefixed names: ``e-category-label``, ``add-field``)."""
    from django import forms as django_forms

    editor = FormEditor(managed(key))
    data: dict[str, Any] = {}
    for form in [row.form for row in editor.rows] + [editor.add_form]:
        for bound in form:
            value = bound.value()
            if isinstance(bound.field, django_forms.BooleanField):
                if value:
                    data[bound.html_name] = "on"
            elif value is not None:
                data[bound.html_name] = value
    for name, value in changed.items():
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    return data


def test_manageable_forms_are_listed_with_the_default_form():
    listed = managed_forms.forms_for(ArticleIndex)
    assert [(form.key, form.default) for form in listed] == [
        ("testapp.article", True),
        ("testapp.articles", False),
    ]
    assert listed[1].title == "Article search"
    assert listed[1].form_class is ManagedArticleForm


def test_a_manageable_form_needs_a_key_and_its_own_key():
    with pytest.raises(ImproperlyConfigured, match="needs Meta.key"):

        class NoKey(SearchForm):
            class Meta:
                index = ArticleIndex
                manageable = True

    with pytest.raises(ImproperlyConfigured, match="Two search forms use the key"):

        class Clash(SearchForm):
            class Meta:
                index = ArticleIndex
                manageable = True
                key = "testapp.articles"


def test_a_subclass_in_code_is_the_same_form_extended():
    class ProjectForm(ManagedArticleForm):
        extra = QueryField(required=False)

    try:
        assert managed().form_class is ProjectForm
        setting("category", label="Section")
        assert ProjectForm().fields["category"].label == "Section", (
            "the admin's settings apply to the extension too"
        )
    finally:
        managed_forms._registry["testapp.articles"] = ManagedArticleForm


def test_the_code_is_the_default_and_the_admin_adjusts_on_top():
    assert list(ManagedArticleForm().fields) == [
        "q",
        "category",
        "tags",
        "views",
        "popular",
        "sort",
    ]
    setting("tags", hidden=True)
    setting("views", position=5, label="Popularity")
    setting("category", facet_size=3)
    setting("popular", position=1)
    form = ManagedArticleForm()
    assert list(form.fields) == ["popular", "views", "q", "category", "sort"]
    assert form.fields["views"].label == "Popularity"
    category = form.fields["category"]
    assert isinstance(category, FacetField) and category.param.size == 3
    own = ManagedArticleForm.base_fields["category"]
    assert isinstance(own, FacetField)
    assert own.param.size == 10, "the code's own field is untouched"


def test_locked_entries_ignore_settings():
    setting("q", hidden=True, label="Nope")
    form = ManagedArticleForm()
    assert "q" in form.fields and form.fields["q"].label != "Nope"
    with pytest.raises(changes.ChangeError, match="locked"):
        changes.save_entry(managed(), "q", changes.EntryValues(hidden=True))


def test_buckets_replace_a_range_on_the_page(articles, client: Client):
    FieldConfig.objects.create(
        index_name="testapp.article", name="views", facetable=True
    )
    setting(
        "views",
        buckets=[{"label": "Popular", "from": 100}, {"label": "Quiet", "to": 100}],
    )
    views = ManagedArticleForm().fields["views"]
    assert isinstance(views, FacetField) and isinstance(views.param, params.Buckets)
    page = client.get("/managed/", {"views": "100.."}).content.decode()
    assert "Popular (2)" in page and "Quiet (1)" in page
    data = client.get("/managed.json", {"views": "100.."}).json()
    assert data["total"] == 2


def test_added_entries_are_facets_on_other_index_fields(articles, client: Client):
    changes.add_entry(managed(), field="topics", label="Subjects")
    configuration.loader.invalidate()
    topics = ManagedArticleForm().fields["topics"]
    assert isinstance(topics, FacetField) and topics.label == "Subjects"
    with pytest.raises(changes.ChangeError, match="isn't a facet"):
        changes.add_entry(managed(), field="views", name="views_facet")
    changes.add_entry(managed(), field="views", name="views_range", kind="range")
    configuration.loader.invalidate()
    assert isinstance(ManagedArticleForm().fields["views_range"], RangeField)
    changes.remove_entry(managed(), "topics")
    configuration.loader.invalidate()
    assert "topics" not in ManagedArticleForm().fields


def test_value_groups_are_offered_by_choice(articles):
    FieldConfig.objects.create(
        index_name="testapp.article",
        name="category",
        groups=[{"label": "Tech", "values": ["dev"], "contains": []}],
    )
    configuration.loader.invalidate()
    category = ManagedArticleForm().fields["category"]
    assert isinstance(category, FacetField)
    assert category.param.field.name == "category", "a code form shows raw values"
    setting("category", values="grouped")
    category = ManagedArticleForm().fields["category"]
    assert isinstance(category, FacetField)
    assert category.param.field.name == "category_grouped"
    default = managed_forms.default_form(ArticleIndex)().fields["category"]
    assert isinstance(default, FacetField)
    assert default.param.field.name == "category_grouped", "the default form groups"


def test_the_forms_tab_saves_what_it_shows(admin_client: Client):
    page = admin_client.get(FORMS).content.decode()
    assert "Default form" in page and "Article search" in page
    admin_client.post(
        MANAGED,
        form_page_data(
            **{
                "e-category-label": "Section",
                "e-tags-shown": None,
                "e-views-position": "5",
                "add-field": "topics",
                "add-label": "Subjects",
            }
        ),
    )
    saved = {
        row.name: row for row in FormSetting.objects.filter(form="testapp.articles")
    }
    assert saved["category"].label == "Section"
    assert saved["tags"].hidden
    assert saved["views"].position == 5
    assert (saved["topics"].field, saved["topics"].label) == ("topics", "Subjects")
    assert "popular" not in saved, "untouched entries keep following the code"
    admin_client.post(
        MANAGED, form_page_data(**{"e-topics-remove": "on", "e-category-label": ""})
    )
    assert set(FormSetting.objects.values_list("name", flat=True)) == {"tags", "views"}


def test_the_forms_tab_needs_its_permissions(client: Client):
    viewer = User.objects.create_user("viewer", is_staff=True, password="x")
    viewer.user_permissions.add(Permission.objects.get(codename="view_indexjob"))
    client.force_login(viewer)
    page = client.get(MANAGED).content.decode()
    assert "changing it needs permission" in page
    assert client.post(MANAGED, form_page_data()).status_code == 403


def test_the_assistant_adjusts_forms(articles):
    listed = {form["key"]: form for form in mcp_tools.list_forms("testapp.article")}
    assert [entry["name"] for entry in listed["testapp.articles"]["entries"]][:2] == [
        "q",
        "category",
    ]
    changed = mcp_tools.configure_form(
        "testapp.article",
        "category",
        form="testapp.articles",
        label="Section",
        facet_size=5,
    )
    category = next(e for e in changed["entries"] if e["name"] == "category")
    assert (category["label"], category["facet_size"]) == ("Section", 5)
    added = mcp_tools.add_to_form("testapp.article", "topics", form="testapp.articles")
    assert any(entry["name"] == "topics" for entry in added["entries"])
    mcp_tools.remove_from_form("testapp.article", "topics", form="testapp.articles")
    assert not FormSetting.objects.filter(name="topics").exists()


def test_the_assistant_sets_widget_options(articles):
    listed = {form["key"]: form for form in mcp_tools.list_forms("testapp.article")}
    entries = {e["name"]: e for e in listed["testapp.articles"]["entries"]}
    checkboxes = next(
        w for w in entries["category"]["widgets"] if w["name"] == "checkboxes"
    )
    assert set(checkboxes["options"]) == {"visible", "search"}
    changed = mcp_tools.configure_form(
        "testapp.article",
        "category",
        form="testapp.articles",
        widget_options={"visible": 2},
    )
    category = next(e for e in changed["entries"] if e["name"] == "category")
    assert category["widget_options"] == {"visible": 2}


def test_the_builder_previews_changes_without_saving_them(
    articles, admin_client: Client
):
    preview = MANAGED + "preview/"
    saved = admin_client.get(preview).content.decode()
    assert (
        "<legend>Category</legend>" in saved and "documents before filtering" in saved
    )
    tried = admin_client.post(
        preview,
        form_page_data(
            **{
                "e-category-label": "Section",
                "e-category-widget": "dropdown",
                "e-tags-shown": None,
            }
        ),
    ).content.decode()
    assert "Section" in tried and "<select" in tried
    assert "<legend>Tags</legend>" not in tried
    assert not FormSetting.objects.exists(), "a preview saves nothing"
    assert "<legend>Tags</legend>" in admin_client.get(preview).content.decode()
    bad = admin_client.post(
        preview, form_page_data(**{"e-category-checkboxes-visible": "0"})
    ).content.decode()
    assert "Fix the marked entries" in bad


def test_the_builder_saves_widgets_and_their_options(admin_client: Client):
    admin_client.post(
        MANAGED,
        form_page_data(
            **{
                "e-category-widget": "",
                "e-category-checkboxes-visible": "2",
                "e-category-checkboxes-search": "always",
            }
        ),
    )
    saved = FormSetting.objects.get(name="category")
    assert saved.widget_options == {"visible": 2, "search": "always"}
    # Options left at their defaults aren't stored.
    admin_client.post(
        MANAGED,
        form_page_data(
            **{
                "e-category-checkboxes-visible": "",
                "e-category-checkboxes-search": "auto",
            }
        ),
    )
    assert not FormSetting.objects.filter(name="category").exists()
    page = admin_client.get(MANAGED).content.decode()
    assert "Shown at first" in page and 'value="dropdown"' in page


def test_the_preview_tries_ticks_and_filters_being_added(
    articles, admin_client: Client
):
    preview = MANAGED + "preview/"
    data = form_page_data(**{"add-field": "topics"})
    data["sift_preview"] = "category=food"
    page = admin_client.post(preview, data).content.decode()
    assert "1 document matches" in page
    assert re.search(r'value="food"[^>]*checked', page)
    assert "<legend>Topics</legend>" in page, "the filter being added shows"
    assert not FormSetting.objects.exists()


def test_buckets_on_a_field_no_longer_a_facet_are_left_out(articles):
    setting("views", buckets=[{"label": "Popular", "from": 100}])
    views = ManagedArticleForm().fields["views"]
    assert isinstance(views, RangeField), "the code's own entry, not broken buckets"
    form = ManagedArticleForm(data={})
    form.get_search(ArticleIndex.search()).execute()


def test_a_search_box_reads_with_the_profile_its_page_picks(articles):
    from django_sift.models import ProfileField, SearchProfile

    profile = SearchProfile.objects.create(
        index_name="testapp.article", key="tags_only"
    )
    ProfileField.objects.create(profile=profile, field="title", boost=1, match="phrase")
    setting("q", form="testapp.article", profile="tags_only")
    form = managed_forms.default_form(ArticleIndex)(data={"q": "search engines"})
    spec = form.get_search(ArticleIndex.search()).spec
    assert "Phrase" in type(spec.query).__name__, "read as the profile says"
    # A profile deleted since: the search box goes back to the form's own.
    profile.delete()
    configuration.loader.invalidate()
    form = managed_forms.default_form(ArticleIndex)(data={"q": "search engines"})
    assert (
        "Phrase" not in type(form.get_search(ArticleIndex.search()).spec.query).__name__
    )
