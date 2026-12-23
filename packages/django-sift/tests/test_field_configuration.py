import json

from django.test import Client

import pytest

from django_sift import configuration
from django_sift.configuration import drift
from django_sift.forms import SortField
from django_sift.forms.managed import default_form
from django_sift.models import AppliedSchema, FieldConfig
from python_sift import indexing
from python_sift.backends.base.handler import backends
from tests.helpers import added_field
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


@pytest.mark.parametrize(
    "row",
    [
        {"origin": "code", "source": "attributes", "key": "color"},
        {"origin": "attribute", "source": "", "key": "color", "type": "keyword"},
        {"origin": "attribute", "source": "attributes", "key": "color"},
        {"origin": "variant", "variant_of": ""},
    ],
)
def test_a_field_configuration_has_what_its_origin_needs(row):
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        FieldConfig.objects.create(index_name="testapp.article", name="color", **row)


def test_settings_override_the_code():
    FieldConfig.objects.create(
        index_name="testapp.article", name="body", searchable=False
    )
    FieldConfig.objects.create(
        index_name="testapp.article", name="category", label="Section"
    )
    reload()
    assert ArticleIndex.get_field("body").searchable is False
    assert ArticleIndex.get_field("category").label == "Section"
    indexing.update(ArticleIndex)
    assert titles(ArticleIndex.search("search")) == ["Django search", "Search engines"]


def test_added_fields_index_attributes():
    added_field(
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
    added_field(index_name="testapp.article", name="gone", source="nowhere", key="x")
    added_field(index_name="testapp.article", name="title", source="meta", key="size")
    reload()
    indexing.update(ArticleIndex)
    assert "gone" not in ArticleIndex.get_fields()
    assert ArticleIndex.search("search").execute().total == 3, "searches still work"
    kinds = sorted(notice.kind for notice in drift.notices(ArticleIndex))
    assert kinds == ["broken", "broken"]


def test_code_changes_under_an_override_are_noticed():
    FieldConfig.objects.create(
        index_name="testapp.article",
        name="category",
        facetable=False,
        code_defaults={"facetable": False},  # what the code said back then
    )
    FieldConfig.objects.create(index_name="testapp.article", name="removed_field")
    notices = {notice.subject: notice for notice in drift.notices(ArticleIndex)}
    assert notices["category"].kind == "changed"
    assert "facetable" in notices["category"].message
    assert notices["removed_field"].kind == "removed"


def test_pending_changes_until_a_rebuild():
    drift.record_applied(ArticleIndex, "default")
    assert drift.pending_changes(ArticleIndex, "default") == []
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    FieldConfig.objects.create(
        index_name="testapp.article", name="category", filterable=False
    )
    reload()
    changes = drift.pending_changes(ArticleIndex, "default")
    assert drift.Change("size", "added") in changes
    assert drift.Change("category", "changed", ("filterable",)) in changes
    FieldConfig.objects.create(
        index_name="testapp.article", name="title", label="Headline"
    )
    reload()
    assert len(drift.pending_changes(ArticleIndex, "default")) == 2, (
        "labels don't count"
    )


def test_index_pages_show_fields_attributes_and_pending(admin_client: Client):
    indexing.update(ArticleIndex)
    drift.record_applied(ArticleIndex, "default")
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    reload()
    overview = admin_client.get(DETAIL).content.decode()
    assert (
        "1 setting waiting for a rebuild" in overview and "Size: new field" in overview
    )
    fields = admin_client.get(FIELDS).content.decode()
    assert "from meta.size" in fields, "added fields listed with the code's"
    assert f'href="{FIELDS}category/"' in fields, "each field has its page"
    assert "first_tag" in admin_client.get(ADD_FIELD).content.decode(), (
        "unused attributes offered"
    )


def test_rebuilding_from_the_admin_applies_the_configuration(
    admin_client: Client, django_capture_on_commit_callbacks
):
    drift.record_applied(ArticleIndex, "default")
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    reload()
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(f"{DETAIL}run/", {"action": "rebuild", "backend": "default"})
    assert drift.pending_changes(ArticleIndex, "default") == []
    assert (
        AppliedSchema.objects.get(backend="default").signature["size"]["type"]
        == "keyword"
    )


def test_field_setting_form_validates_against_the_code(admin_client: Client):
    response = admin_client.post(
        "/admin/django_sift/fieldconfig/add/",
        {
            "index_name": "testapp.article",
            "name": "nope",
            "origin": "code",
            "options": "{}",
            "groups": "[]",
        },
    )
    assert "has no field nope" in response.content.decode()
    form = admin_client.get(
        "/admin/django_sift/fieldconfig/add/?index_name=testapp.article&name=category"
    ).content.decode()
    assert "Code default (yes)" in form


def test_saving_a_setting_records_the_code_defaults(admin_client: Client):
    admin_client.post(
        "/admin/django_sift/fieldconfig/add/",
        {
            "index_name": "testapp.article",
            "name": "category",
            "origin": "code",
            "groups": "[]",
            "enabled": "on",
            "facetable": "false",
            "searchable": "unknown",
            "filterable": "unknown",
            "sortable": "unknown",
            "options": "{}",
        },
    )
    setting = FieldConfig.objects.get(name="category")
    assert setting.facetable is False
    assert setting.code_defaults["facetable"] is True


def test_added_field_form_refuses_clashes_and_unknown_sources(admin_client: Client):
    response = admin_client.post(
        "/admin/django_sift/fieldconfig/add/",
        {
            "index_name": "testapp.article",
            "name": "title",
            "origin": "attribute",
            "source": "meta",
            "key": "size",
            "type": "keyword",
            "boost": 1,
            "options": "{}",
            "groups": "[]",
        },
    )
    assert "already has a field with this name" in response.content.decode()
    assert not FieldConfig.objects.exclude(origin="code").exists()


def test_the_backends_see_added_fields(settings):
    """A search backend sets up storage for added fields like for code fields."""
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "sqlite": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()
    added_field(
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


def test_the_default_form_follows_the_index_fields():
    form = default_form(ArticleIndex)()
    assert list(form.fields)[:2] == ["q", "category"]
    assert form.fields["views"].label == "Views", "numbers are ranges"
    assert "views_min" not in form.fields and form["views"].field
    sort = form.fields["sort"]
    assert isinstance(sort, SortField)
    sort_labels = sort.param.labels
    assert sort_labels["views"] == "Views, low to high"
    assert sort_labels["-views"] == "Views, high to low"


def test_default_form_is_rebuilt_when_the_fields_change():
    first = default_form(ArticleIndex)
    assert default_form(ArticleIndex) is first
    added_field(
        index_name="testapp.article",
        name="size",
        source="meta",
        key="size",
        facetable=True,
    )
    reload()
    rebuilt = default_form(ArticleIndex)
    assert rebuilt is not first and "size" in rebuilt.base_fields


def test_views_with_only_an_index_use_the_default_form(client: Client):
    indexing.update(ArticleIndex)
    added_field(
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
    assert data["form"]["size"] == {
        "label": "Length",
        "kind": "facet",
        "widget": "checkboxes",
        "options": {"search": "auto", "visible": None},
        "searchable": False,
    }
    assert {b["value"] for b in data["facets"]["size"]} == {"long", "short"}


FIELDS = DETAIL + "fields/"
ADD_FIELD = DETAIL + "add-field/"
API = DETAIL + "api/"


def field_data(name, **changed):
    """A field page's form as the browser submits it, with ``changed`` applied."""
    from django_sift.configuration import changes

    values = changes.field_values(ArticleIndex, name)
    added = FieldConfig.objects.exclude(origin="code").filter(name=name).exists()

    def tri(value):
        if value is None:
            return "no" if added else ""
        return "yes" if value else "no"

    data = {
        **{
            flag: tri(getattr(values, flag))
            for flag in ("searchable", "filterable", "facetable", "sortable")
        },
        "label": values.label,
        "boost": "" if values.boost is None else values.boost,
        "language": values.language,
        "analyzer": values.analyzer.name if values.analyzer else values.analyzer_preset,
        "groups": json.dumps(values.groups),
        "options": json.dumps(values.options) if values.options else "",
    }
    data.update(changed)
    return data


def test_editing_a_field_saves_only_what_changed(admin_client: Client):
    response = admin_client.post(
        FIELDS + "category/", field_data("category", facetable="no", label="Section")
    )
    assert response.status_code == 302
    setting = FieldConfig.objects.get()
    assert (setting.name, setting.facetable, setting.label) == (
        "category",
        False,
        "Section",
    )
    assert setting.code_defaults["facetable"] is True
    assert ArticleIndex.get_field("category").facetable is False


def test_back_to_defaults_or_reset_removes_the_setting(admin_client: Client):
    admin_client.post(FIELDS + "category/", field_data("category", facetable="no"))
    admin_client.post(FIELDS + "category/", field_data("category", facetable=""))
    assert not FieldConfig.objects.exists(), "nothing left but the code's values"
    admin_client.post(FIELDS + "category/", field_data("category", label="Section"))
    admin_client.post(FIELDS + "category/", {"action": "reset"})
    assert not FieldConfig.objects.exists()


def test_engine_options_are_checked_and_saved(analyzing, admin_client: Client):
    response = admin_client.post(
        FIELDS + "title/", field_data("title", options='{"elasticsearch": 1}')
    )
    assert "Options are per engine" in response.content.decode()
    assert not FieldConfig.objects.exists()
    admin_client.post(
        FIELDS + "title/",
        field_data("title", options='{"elasticsearch": {"index_options": "offsets"}}'),
    )
    assert FieldConfig.objects.get().options == {
        "elasticsearch": {"index_options": "offsets"}
    }


def test_engines_that_read_no_field_settings_get_no_controls_for_them(
    admin_client: Client,
    monkeypatch,
):
    from python_sift.backends.base.features import Feature, Features

    backend = backends["default"]
    supported = frozenset(Feature) - {
        Feature.TEXT_LANGUAGE,
        Feature.TEXT_STEMMING,
        Feature.TEXT_ANALYZERS,
    }
    monkeypatch.setattr(
        backend, "features", backend.features.within(Features(supported=supported))
    )
    FieldConfig.objects.create(
        index_name="testapp.article",
        name="title",
        language="nl",
        options={"elasticsearch": {"index_options": "offsets"}},
    )
    configuration.loader.invalidate()
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert 'name="language"' not in page and 'name="analyzer"' not in page
    assert 'name="options"' not in page and "Search engine options" not in page
    assert "Its language is set to Dutch, but the memory backend" in page
    assert "It has search engine options, which the memory backend doesn" in page
    admin_client.post(
        FIELDS + "title/", field_data("title", boost="2", language="", options="")
    )
    saved = FieldConfig.objects.get()
    assert (saved.boost, saved.language) == (2, "nl"), "hidden settings are kept"
    assert saved.options == {"elasticsearch": {"index_options": "offsets"}}


def test_adding_and_removing_attribute_fields(admin_client: Client):
    response = admin_client.post(
        ADD_FIELD,
        {
            "n-meta-size-add": "on",
            "n-meta-size-name": "size",
            "n-meta-size-label": "Length",
            "n-meta-size-type": "keyword",
            "n-meta-first_tag-name": "first_tag",
            "n-meta-first_tag-type": "keyword",
        },
    )
    assert response["Location"] == FIELDS + "size/", "on to the new field's page"
    added = FieldConfig.objects.exclude(origin="code").get()
    assert (added.name, added.label, added.facetable) == ("size", "Length", True)
    assert ArticleIndex.field("size").facetable
    admin_client.post(FIELDS + "size/", {"action": "remove"})
    assert not FieldConfig.objects.exclude(origin="code").exists()


def test_field_changes_reach_other_processes_only_once_committed(
    admin_client: Client, django_capture_on_commit_callbacks, monkeypatch
):
    bumped = []
    monkeypatch.setattr(configuration.loader, "invalidate", lambda: bumped.append(1))
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(FIELDS + "category/", field_data("category", label="Topic"))
        admin_client.post(FIELDS + "category/", {"action": "reset"})
        assert not bumped, "a version bumped before commit lets old rows load"
    assert bumped


def test_an_added_field_others_read_is_kept_with_the_reason(admin_client: Client):
    from django_sift.configuration import changes
    from django_sift.models import FormSetting

    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    reload()
    changes.add_variant(ArticleIndex, "size", "words")
    reload()
    response = admin_client.post(FIELDS + "size/", {"action": "remove"}, follow=True)
    assert "has variants (size_words): remove them first" in response.content.decode()
    assert FieldConfig.objects.filter(name="size").exists()
    FieldConfig.objects.filter(name="size_words").delete()
    FormSetting.objects.create(form="testapp.article", name="length", field="size")
    with pytest.raises(changes.ChangeError, match="length on Standard search page"):
        changes.remove_added_field(ArticleIndex, "size")
    FormSetting.objects.all().delete()
    changes.remove_added_field(ArticleIndex, "size")
    assert not FieldConfig.objects.filter(name="size").exists()


def test_a_taken_name_adds_nothing(admin_client: Client):
    response = admin_client.post(
        ADD_FIELD,
        {
            "n-meta-size-add": "on",
            "n-meta-size-name": "title",
            "n-meta-size-type": "keyword",
            "n-meta-first_tag-name": "first_tag",
            "n-meta-first_tag-type": "keyword",
        },
    )
    assert response.status_code == 200
    assert "already has a field" in response.content.decode()
    assert not FieldConfig.objects.exclude(origin="code").exists()


def test_viewers_cant_change_fields():
    from django.contrib.auth.models import Permission, User

    viewer = User.objects.create_user("viewer", is_staff=True)
    viewer.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client = Client()
    client.force_login(viewer)
    page = client.get(FIELDS + "category/").content.decode()
    assert "Changing it needs permission" in page
    assert client.post(FIELDS + "category/", field_data("category")).status_code == 403
    assert client.get(ADD_FIELD).status_code == 403
    assert "Add a field" not in client.get(FIELDS).content.decode()


def test_changes_waiting_for_a_rebuild_are_named_by_label():
    from django_sift.console.status import describe

    assert describe(ArticleIndex, drift.Change("gone", "removed")) == (
        "Gone: no longer a field"
    )
    changed = drift.Change("category", "changed", ("facetable", "analyzer"))
    assert describe(ArticleIndex, changed) == (
        "Category: Filter list, word handling changed"
    )


def test_a_missing_index_says_to_rebuild(admin_client: Client, monkeypatch):
    class NotFoundError(Exception):
        status_code = 404

    def fail(*args, **kwargs):
        raise NotFoundError("index_not_found_exception")

    monkeypatch.setattr(ArticleIndex, "partitions", fail)
    overview = admin_client.get(DETAIL).content.decode()
    assert "been built here yet" in overview
    assert "index_not_found_exception" in overview, "kept for developers"
    assert "be reached" not in overview
