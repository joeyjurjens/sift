"""django-sift's MCP tools: gated by the admin's permissions, writing the
same rows as the admin."""

import asyncio
from typing import Any

from django.contrib.auth.models import Permission, User

import pytest
from mcp import Client

from django_mcp_tools import registry
from django_mcp_tools.context import Caller, calling_as
from django_sift import configuration, mcp_tools
from django_sift.models import Analyzer, FieldConfig
from sift import indexing
from sift.backends.handler import backends
from tests.test_analyzers import ExplainingBackend
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

LOOKING = {
    "sift_list_forms",
    "sift_list_profiles",
    "sift_list_indexes",
    "sift_describe_index",
    "sift_list_analyzers",
    "sift_try_analyzer",
}
SANDBOX = {"sift_sample_attributes", "sift_search", "sift_list_values"}
EDITING = {
    "sift_configure_field",
    "sift_add_field",
    "sift_add_variant",
    "sift_remove_added_field",
    "sift_set_value_looks",
}


@pytest.fixture(autouse=True)
def reset():
    yield
    configuration.loader.invalidate()
    backends.close_all()


@pytest.fixture
def articles(settings) -> None:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)


@pytest.fixture
def explaining(settings) -> None:
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "explaining": {"BACKEND": f"{ExplainingBackend.__module__}.ExplainingBackend"},
    }
    backends.close_all()


def staff(name: str, *codenames: str) -> User:
    person = User.objects.create_user(name, is_staff=True)
    for codename in codenames:
        person.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="django_sift", codename=codename
            )
        )
    return User.objects.get(pk=person.pk)  # fresh permission cache


def sift_tools(person: Any) -> set[str]:
    return {
        item.tool.name
        for item in registry.for_user(person)
        if item.name.startswith("sift_")
    }


def through_client(person: Any, tool: str, **arguments: Any) -> Any:
    server = registry.server(person)

    async def talk() -> Any:
        async with Client(server) as client:
            return await client.call_tool(tool, arguments)

    with calling_as(Caller(person)):
        return asyncio.run(talk())


def test_tools_follow_the_admin_permissions():
    assert sift_tools(staff("nobody")) == set()
    assert sift_tools(staff("viewer", "view_indexjob")) == LOOKING
    assert (
        sift_tools(staff("tester", "view_indexjob", "use_sandbox")) == LOOKING | SANDBOX
    )
    editor = staff(
        "editor",
        "view_indexjob",
        "add_fieldconfig",
        "change_fieldconfig",
        "delete_fieldconfig",
    )
    assert sift_tools(editor) == LOOKING | EDITING
    everything = User.objects.create_superuser("root")
    assert sift_tools(everything) == (
        LOOKING
        | SANDBOX
        | EDITING
        | {
            "sift_save_analyzer",
            "sift_run_index_job",
            "sift_configure_form",
            "sift_add_to_form",
            "sift_remove_from_form",
            "sift_set_form_rules",
            "sift_set_form_picking",
            "sift_configure_profile",
        }
    )


@pytest.mark.django_db(transaction=True)
def test_failures_reach_the_assistant_as_their_message():
    viewer = staff("viewer", "view_indexjob")
    result = through_client(viewer, "sift_describe_index", index="nope")
    assert result.is_error
    assert "No index 'nope'. Indexes:" in result.content[0].text
    assert "testapp.article" in result.content[0].text


@pytest.mark.django_db(transaction=True)
def test_a_tool_answers_through_the_protocol():
    result = through_client(staff("viewer", "view_indexjob"), "sift_list_analyzers")
    assert not result.is_error
    built_in = result.structured_content["built_in"]
    names = {analyzer["name"]: analyzer for analyzer in built_in}
    assert names["names"]["example"] == {
        "stored": "Zoë Saldaña",
        "search": "zoe saldana",
    }


def test_describe_shows_where_each_field_comes_from():
    FieldConfig.objects.create(
        index_name="testapp.article", name="category", label="Section"
    )
    configuration.loader.invalidate()
    described = mcp_tools.describe_index("testapp.article")
    fields = {field["name"]: field for field in described["fields"]}
    assert fields["category"]["origin"] == "configured"
    assert fields["category"]["label"] == "Section"
    assert fields["title"]["origin"] == "code"
    assert "meta" in described["attribute_sources"]


def test_configuring_a_field_changes_only_what_is_given():
    configuration.record_applied(ArticleIndex, "default")
    mcp_tools.configure_field("testapp.article", "title", label="Headline")
    changed = mcp_tools.configure_field(
        "testapp.article", "title", analyzer="names", facetable="no"
    )
    setting = FieldConfig.objects.get(name="title")
    assert (setting.label, setting.analyzer_preset, setting.facetable) == (
        "Headline",
        "names",
        False,
    )
    assert changed["field"]["analyzer"] == "names"
    assert "title: analyzer changed" in changed["pending"]["default"]
    mcp_tools.configure_field(
        "testapp.article", "title", label="", analyzer="", facetable="default"
    )
    assert not FieldConfig.objects.filter(name="title").exists(), (
        "back to the code's, like the Fields tab"
    )


def test_unknown_analyzers_are_named_with_the_choices():
    with pytest.raises(ValueError, match="No analyzer 'fancy'. Known: standard, names"):
        mcp_tools.configure_field("testapp.article", "title", analyzer="fancy")


def test_attributes_are_sampled_and_added_as_fields(articles):
    sampled = mcp_tools.sample_attributes("testapp.article")
    size = next(entry for entry in sampled["meta"] if entry["key"] == "size")
    assert size["field"] is None
    mcp_tools.add_field(
        "testapp.article", source="meta", key="size", name="size", type="keyword"
    )
    added = FieldConfig.objects.exclude(origin="code").get(name="size")
    assert (added.facetable, added.searchable) == (True, False)
    sampled = mcp_tools.sample_attributes("testapp.article")
    assert next(e for e in sampled["meta"] if e["key"] == "size")["field"] == "size"
    with pytest.raises(ValueError, match="already has a field 'size'"):
        mcp_tools.add_field(
            "testapp.article", source="meta", key="size", name="size", type="keyword"
        )
    mcp_tools.remove_added_field("testapp.article", "size")
    assert not FieldConfig.objects.exclude(origin="code").exists()


def test_analyzers_are_tried_before_they_are_saved(explaining):
    tried = mcp_tools.try_analyzer(
        "Desk Lamp", query="LAMP", steps=[{"kind": "lowercase"}]
    )
    assert tried["backend"] == "explaining"
    assert tried["stored"][-1]["tokens"] == ["desk", "lamp", "des"]
    assert (tried["finds_text"], tried["missing_tokens"]) == (True, [])
    missed = mcp_tools.try_analyzer("Desk Lamp", query="chair", analyzer="standard")
    assert (missed["finds_text"], missed["missing_tokens"]) == (False, ["chair"])
    saved = mcp_tools.save_analyzer(
        "typing", steps=[{"kind": "lowercase"}, {"kind": "prefixes", "min": 2}]
    )
    assert saved["steps"] == [{"kind": "lowercase"}, {"kind": "prefixes", "min": 2}]
    assert Analyzer.objects.get(name="typing").steps.count() == 2
    with pytest.raises(ValueError, match="built-in analyzer"):
        mcp_tools.save_analyzer("names", steps=[])
    with pytest.raises(ValueError, match="Step 1: kind must be one of"):
        mcp_tools.try_analyzer("x", steps=[{"kind": "magic"}])


def test_searches_use_the_form_and_filters(articles):
    found = mcp_tools.search("testapp.article", q="search", params={"category": "dev"})
    assert found["total"] == 2
    assert {hit["id"] for hit in found["hits"]} == {
        str(article.pk) for article in Article.objects.filter(category="dev")
    }
    ranged = mcp_tools.search("testapp.article", filters=["views__range=40,600"])
    assert ranged["total"] == 2


def test_indexes_are_listed_with_their_backends(articles):
    listed = {index["name"]: index for index in mcp_tools.list_indexes()}
    article = listed["testapp.article"]
    assert article["backends"][0] == {
        "backend": "default",
        "documents": 3,
        "pending": [],
    }


@pytest.mark.django_db
def test_the_assistant_tunes_profiles_and_search_boxes():
    from django_sift import mcp_tools
    from django_sift.models import FormSetting, SearchProfile

    listed = {p["key"]: p for p in mcp_tools.list_profiles("testapp.article")}
    assert [f["field"] for f in listed["main"]["fields"]] == ["title", "body"]
    after = mcp_tools.configure_profile(
        "testapp.article",
        "titles",
        fields=[{"field": "title", "boost": 2, "match": "prefix"}],
        label="Titles",
    )
    titles = next(p for p in after if p["key"] == "titles")
    assert titles["set_here"] and titles["fields"][0]["match"] == "prefix"
    changed = mcp_tools.configure_form(
        "testapp.article", "q", form="testapp.article", profile="titles"
    )
    search_box = next(e for e in changed["entries"] if e["name"] == "q")
    assert search_box["profile"] == "titles" and "titles" in search_box["profiles"]
    assert FormSetting.objects.get(name="q").profile == "titles"
    mcp_tools.configure_profile("testapp.article", "titles", reset=True)
    assert not SearchProfile.objects.exists()
