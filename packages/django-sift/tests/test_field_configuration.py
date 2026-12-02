from django import forms as django_forms
from django.test import Client

import pytest

from django_sift import configuration
from django_sift.forms import FacetField, SortField, configured_form
from django_sift.models import AddedField, AppliedSchema, FieldSetting
from sift import indexing
from sift.backends.handler import backends
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db
DETAIL = "/admin/django_sift/searchindex/testapp.article/"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(
        title="Django search",
        body="On search",
        category="dev",
        tags="python",
        views=500,
    )
    Article.objects.create(
        title="Search engines", body="Lucene", category="dev", tags="search", views=50
    )
    Article.objects.create(
        title="Gardening", body="search for weeds", category="home", views=10
    )
    yield
    configuration.loader.invalidate()


def reload():
    """Rows saved inside a test's transaction: tell the loader directly."""
    configuration.loader.invalidate()


def titles(search):
    return sorted(hit.doc.title for hit in search.execute())


def test_settings_override_the_code():
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="body", searchable=False
    )
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="category", label="Section"
    )
    reload()
    assert ArticleIndex.get_field("body").searchable is False
    assert ArticleIndex.get_field("category").label == "Section"
    indexing.update(ArticleIndex)
    assert titles(ArticleIndex.search("search")) == ["Django search", "Search engines"]


def test_added_fields_index_attributes():
    AddedField.objects.create(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        facetable=True,
    )
    reload()
    indexing.update(ArticleIndex)
    results = ArticleIndex.search().facet(ArticleIndex.field("size").terms()).execute()
    assert {b.value: b.count for b in results.facets["size"].buckets} == {
        "short": 2,
        "long": 1,
    }
    assert titles(ArticleIndex.search().filter(size="long")) == ["Django search"]
    hit = ArticleIndex.search("gardening").execute().hits[0]
    assert hit.doc.size == "short"


def test_broken_added_fields_are_left_out_and_reported():
    AddedField.objects.create(
        index_name="testapp.article", name="gone", source="nowhere", key="x"
    )
    AddedField.objects.create(
        index_name="testapp.article", name="title", source="meta", key="size"
    )
    reload()
    indexing.update(ArticleIndex)
    assert "gone" not in ArticleIndex.get_fields()
    assert ArticleIndex.search("search").execute().total == 3, "searches still work"
    kinds = sorted(notice.kind for notice in configuration.notices(ArticleIndex))
    assert kinds == ["broken", "broken"]


def test_code_changes_under_an_override_are_noticed():
    FieldSetting.objects.create(
        index_name="testapp.article",
        field_name="category",
        facetable=False,
        code_defaults={"facetable": False},  # what the code said back then
    )
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="removed_field"
    )
    notices = {notice.subject: notice for notice in configuration.notices(ArticleIndex)}
    assert notices["category"].kind == "changed"
    assert "facetable" in notices["category"].message
    assert notices["removed_field"].kind == "removed"


def test_pending_changes_until_a_rebuild():
    configuration.record_applied(ArticleIndex, "default")
    assert configuration.pending_changes(ArticleIndex, "default") == []
    AddedField.objects.create(
        index_name="testapp.article", name="size", source="meta", key="size"
    )
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="category", filterable=False
    )
    reload()
    changes = configuration.pending_changes(ArticleIndex, "default")
    assert "size: added" in changes
    assert "category: filterable changed" in changes
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="title", label="Headline"
    )
    reload()
    assert len(configuration.pending_changes(ArticleIndex, "default")) == 2, (
        "labels don't count"
    )


def test_index_pages_show_fields_attributes_and_pending(admin_client: Client):
    indexing.update(ArticleIndex)
    configuration.record_applied(ArticleIndex, "default")
    AddedField.objects.create(
        index_name="testapp.article", name="size", source="meta", key="size"
    )
    reload()
    overview = admin_client.get(DETAIL).content.decode()
    assert (
        "Rebuild to apply the field changes" in overview and "size: added" in overview
    )
    fields = admin_client.get(DETAIL + "fields/").content.decode()
    assert "Default (yes)" in fields, "code values shown"
    assert "first_tag" in fields, "unused attributes offered"
    assert "from meta.size" in fields, "added fields in the same table"


def test_rebuilding_from_the_admin_applies_the_configuration(admin_client: Client):
    configuration.record_applied(ArticleIndex, "default")
    AddedField.objects.create(
        index_name="testapp.article", name="size", source="meta", key="size"
    )
    reload()
    admin_client.post(f"{DETAIL}run/", {"action": "rebuild", "backend": "default"})
    assert configuration.pending_changes(ArticleIndex, "default") == []
    assert (
        AppliedSchema.objects.get(backend="default").signature["size"]["type"]
        == "keyword"
    )


def test_field_setting_form_validates_against_the_code(admin_client: Client):
    response = admin_client.post(
        "/admin/django_sift/fieldsetting/add/",
        {
            "index_name": "testapp.article",
            "field_name": "nope",
            "position": 0,
            "options": "{}",
        },
    )
    assert "has no field nope" in response.content.decode()
    form = admin_client.get(
        "/admin/django_sift/fieldsetting/add/?index_name=testapp.article&field_name=category"
    ).content.decode()
    assert "Code default (yes)" in form


def test_saving_a_setting_records_the_code_defaults(admin_client: Client):
    admin_client.post(
        "/admin/django_sift/fieldsetting/add/",
        {
            "index_name": "testapp.article",
            "field_name": "category",
            "facetable": "false",
            "searchable": "unknown",
            "filterable": "unknown",
            "sortable": "unknown",
            "position": 0,
            "options": "{}",
            "in_form": "on",
        },
    )
    setting = FieldSetting.objects.get(field_name="category")
    assert setting.facetable is False
    assert setting.code_defaults["facetable"] is True


def test_added_field_form_refuses_clashes_and_unknown_sources(admin_client: Client):
    response = admin_client.post(
        "/admin/django_sift/addedfield/add/",
        {
            "index_name": "testapp.article",
            "name": "title",
            "source": "meta",
            "key": "size",
            "type": "keyword",
            "boost": 1,
            "position": 0,
            "options": "{}",
        },
    )
    assert "already has a field with this name" in response.content.decode()
    assert not AddedField.objects.exists()


def test_the_backends_see_added_fields(settings):
    """A search backend sets up storage for added fields like for code fields."""
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "sqlite": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()
    AddedField.objects.create(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        facetable=True,
    )
    reload()
    indexing.update(ArticleIndex, using=["sqlite"])
    search = ArticleIndex.search().using("sqlite").filter(size="long")
    assert titles(search) == ["Django search"]


def test_configured_form_defaults():
    form = configured_form(ArticleIndex)()
    assert list(form.fields)[:2] == ["q", "category"]
    assert form.fields["views"].label == "Views", "numbers are ranges"
    assert "views_min" not in form.fields and form["views"].field
    sort = form.fields["sort"]
    assert isinstance(sort, SortField)
    sort_labels = sort.param.labels
    assert sort_labels["views"] == "Views, low to high"
    assert sort_labels["-views"] == "Views, high to low"


def test_configured_form_follows_the_admin():
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="category", in_form=False
    )
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="topics", position=-1, label="Subjects"
    )
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="tags", facet_size=3
    )
    AddedField.objects.create(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        label="Length",
    )
    reload()
    form = configured_form(ArticleIndex)()
    names = list(form.fields)
    assert "category" not in names
    assert names[:2] == ["q", "topics"], "topics moved first"
    assert form.fields["topics"].label == "Subjects"
    assert form.fields["size"].label == "Length", "added fields show up"
    tags = form.fields["tags"]
    assert isinstance(tags, FacetField)
    assert tags.param.size == 3


def test_configured_form_is_rebuilt_when_the_configuration_changes():
    first = configured_form(ArticleIndex)
    assert configured_form(ArticleIndex) is first
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="tags", in_form=False
    )
    reload()
    assert configured_form(ArticleIndex) is not first


def test_views_with_only_an_index_use_the_configured_form(client: Client):
    indexing.update(ArticleIndex)
    AddedField.objects.create(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        label="Length",
    )
    reload()
    indexing.update(ArticleIndex)
    page = client.get("/configured/", {"size": "long"}).content.decode()
    assert "Length" in page and "1 results" in page
    data = client.get("/configured.json", {"q": "search"}).json()
    assert data["form"]["size"] == {"label": "Length", "kind": "facet"}
    assert {b["value"] for b in data["facets"]["size"]} == {"long", "short"}


FIELDS = DETAIL + "fields/"


def page_data(**changes):
    """The Fields tab's form as the page submits it, with ``changes`` applied
    (prefixed names: ``f-category-facetable``, ``n-meta-size-add``)."""
    from django_sift.admin.editor import FieldsEditor

    editor = FieldsEditor(ArticleIndex)
    data = {}
    forms = [row.form for row in editor.rows] + [new.form for new in editor.new_rows]
    for form in forms:
        for bound in form:
            value = bound.value()
            if isinstance(bound.field, django_forms.BooleanField):
                if value:
                    data[bound.html_name] = "on"
            elif value is not None:
                data[bound.html_name] = value
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def test_editing_fields_saves_only_what_changed(admin_client: Client):
    response = admin_client.post(
        FIELDS,
        page_data(**{"f-category-facetable": "no", "f-category-label": "Section"}),
    )
    assert response.status_code == 302
    setting = FieldSetting.objects.get()
    assert (setting.field_name, setting.facetable, setting.label) == (
        "category",
        False,
        "Section",
    )
    assert setting.code_defaults["facetable"] is True
    assert ArticleIndex.get_field("category").facetable is False


def test_back_to_defaults_removes_the_setting(admin_client: Client):
    admin_client.post(FIELDS, page_data(**{"f-category-facetable": "no"}))
    admin_client.post(FIELDS, page_data(**{"f-category-facetable": ""}))
    assert not FieldSetting.objects.exists()


def test_adding_and_removing_attribute_fields(admin_client: Client):
    admin_client.post(
        FIELDS, page_data(**{"n-meta-size-add": "on", "n-meta-size-label": "Length"})
    )
    added = AddedField.objects.get()
    assert (added.name, added.label, added.facetable) == ("size", "Length", True)
    assert ArticleIndex.field("size").facetable
    admin_client.post(FIELDS, page_data(**{"a-size-remove": "on"}))
    assert not AddedField.objects.exists()


def test_order_is_saved_and_followed_by_forms(admin_client: Client):
    admin_client.post(FIELDS, page_data(**{"f-tags-position": "1"}))
    assert FieldSetting.objects.get().position == 1
    assert list(configured_form(ArticleIndex)().fields)[:2] == ["q", "tags"]


def test_invalid_input_saves_nothing(admin_client: Client):
    response = admin_client.post(
        FIELDS,
        page_data(
            **{
                "f-category-facetable": "no",
                "n-meta-size-add": "on",
                "n-meta-size-name": "title",
            }
        ),
    )
    assert response.status_code == 200
    assert "A field with this name exists" in response.content.decode()
    assert not FieldSetting.objects.exists() and not AddedField.objects.exists()


def test_viewers_cant_change_fields():
    from django.contrib.auth.models import Permission, User

    viewer = User.objects.create_user("viewer", is_staff=True)
    viewer.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client = Client()
    client.force_login(viewer)
    assert "changing them needs permission" in client.get(FIELDS).content.decode()
    assert client.post(FIELDS, page_data()).status_code == 403
