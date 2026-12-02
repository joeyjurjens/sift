"""The MCP server: read-only unless allowed, same rows as the admin."""

import asyncio
from typing import Any

import pytest
from mcp import Client

from django_sift import configuration, mcp_server
from django_sift.models import AddedField, Analyzer, FieldSetting
from sift import indexing
from sift.backends.handler import backends
from tests.test_analyzers import ExplainingBackend
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

READING = {
    "list_indexes",
    "describe_index",
    "sample_attributes",
    "list_analyzers",
    "try_analyzer",
    "search",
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


def through_client(server: Any, tool: str | None = None, **arguments: Any) -> Any:
    async def talk() -> Any:
        async with Client(server) as client:
            if tool is None:
                return {item.name for item in (await client.list_tools()).tools}
            return await client.call_tool(tool, arguments)

    return asyncio.run(talk())


@pytest.mark.django_db(transaction=True)
def test_it_only_reads_unless_allowed_to_write_or_rebuild():
    assert through_client(mcp_server.build_server()) == READING
    writing = through_client(mcp_server.build_server(write=True))
    assert writing - READING == {
        "configure_field",
        "add_field",
        "remove_added_field",
        "save_analyzer",
    }
    rebuilding = through_client(mcp_server.build_server(write=True, rebuild=True))
    assert rebuilding - writing == {"run_index_job"}


@pytest.mark.django_db(transaction=True)
def test_failures_reach_the_assistant_as_their_message():
    result = through_client(mcp_server.build_server(), "describe_index", index="nope")
    assert result.is_error
    assert "No index 'nope'. Indexes:" in result.content[0].text
    assert "testapp.article" in result.content[0].text


@pytest.mark.django_db(transaction=True)
def test_a_tool_answers_through_the_protocol():
    result = through_client(mcp_server.build_server(), "list_analyzers")
    assert not result.is_error
    built_in = result.structured_content["built_in"]
    names = {analyzer["name"]: analyzer for analyzer in built_in}
    assert names["names"]["example"] == {
        "stored": "Zoë Saldaña",
        "search": "zoe saldana",
    }


def test_describe_shows_where_each_field_comes_from():
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="category", label="Section"
    )
    configuration.loader.invalidate()
    described = mcp_server.describe_index("testapp.article")
    fields = {field["name"]: field for field in described["fields"]}
    assert fields["category"]["origin"] == "configured"
    assert fields["category"]["label"] == "Section"
    assert fields["title"]["origin"] == "code"
    assert "meta" in described["attribute_sources"]


def test_configuring_a_field_changes_only_what_is_given():
    configuration.record_applied(ArticleIndex, "default")
    mcp_server.configure_field("testapp.article", "title", label="Headline")
    changed = mcp_server.configure_field(
        "testapp.article", "title", analyzer="names", facetable="no"
    )
    setting = FieldSetting.objects.get(field_name="title")
    assert (setting.label, setting.analyzer_preset, setting.facetable) == (
        "Headline",
        "names",
        False,
    )
    assert changed["field"]["analyzer"] == "names"
    assert "title: analyzer changed" in changed["pending"]["default"]
    mcp_server.configure_field(
        "testapp.article", "title", label="", analyzer="", facetable="default"
    )
    assert not FieldSetting.objects.filter(field_name="title").exists(), (
        "back to the code's, like the Fields tab"
    )


def test_unknown_analyzers_are_named_with_the_choices():
    with pytest.raises(ValueError, match="No analyzer 'fancy'. Known: standard, names"):
        mcp_server.configure_field("testapp.article", "title", analyzer="fancy")


def test_attributes_are_sampled_and_added_as_fields(articles):
    sampled = mcp_server.sample_attributes("testapp.article")
    size = next(entry for entry in sampled["meta"] if entry["key"] == "size")
    assert size["field"] is None
    mcp_server.add_field(
        "testapp.article", source="meta", key="size", name="size", type="keyword"
    )
    added = AddedField.objects.get(name="size")
    assert (added.facetable, added.searchable) == (True, False)
    sampled = mcp_server.sample_attributes("testapp.article")
    assert next(e for e in sampled["meta"] if e["key"] == "size")["field"] == "size"
    with pytest.raises(ValueError, match="already has a field 'size'"):
        mcp_server.add_field(
            "testapp.article", source="meta", key="size", name="size", type="keyword"
        )
    mcp_server.remove_added_field("testapp.article", "size")
    assert not AddedField.objects.exists()


def test_analyzers_are_tried_before_they_are_saved(explaining):
    tried = mcp_server.try_analyzer(
        "Desk Lamp", query="LAMP", steps=[{"kind": "lowercase"}]
    )
    assert tried["backend"] == "explaining"
    assert tried["stored"][-1]["tokens"] == ["desk", "lamp", "des"]
    assert (tried["finds_text"], tried["missing_tokens"]) == (True, [])
    missed = mcp_server.try_analyzer("Desk Lamp", query="chair", analyzer="standard")
    assert (missed["finds_text"], missed["missing_tokens"]) == (False, ["chair"])
    saved = mcp_server.save_analyzer(
        "typing", steps=[{"kind": "lowercase"}, {"kind": "prefixes", "min": 2}]
    )
    assert saved["steps"] == [{"kind": "lowercase"}, {"kind": "prefixes", "min": 2}]
    assert Analyzer.objects.get(name="typing").steps.count() == 2
    with pytest.raises(ValueError, match="built-in analyzer"):
        mcp_server.save_analyzer("names", steps=[])
    with pytest.raises(ValueError, match="Step 1: kind must be one of"):
        mcp_server.try_analyzer("x", steps=[{"kind": "magic"}])


def test_searches_use_the_form_and_filters(articles):
    found = mcp_server.search("testapp.article", q="search", params={"category": "dev"})
    assert found["total"] == 2
    assert {hit["id"] for hit in found["hits"]} == {
        str(article.pk) for article in Article.objects.filter(category="dev")
    }
    ranged = mcp_server.search("testapp.article", filters=["views__range=40,600"])
    assert ranged["total"] == 2


def test_indexes_are_listed_with_their_backends(articles):
    listed = {index["name"]: index for index in mcp_server.list_indexes()}
    article = listed["testapp.article"]
    assert article["backends"][0] == {
        "backend": "default",
        "documents": 3,
        "pending": [],
    }
