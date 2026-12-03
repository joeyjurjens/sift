"""Variants the admin adds: a field's value stored another way, from a
recipe, filled when indexing and read by search profiles."""

from django.contrib.auth.models import User
from django.test import Client

import pytest

from django_sift import changes, configuration, mcp_tools, variants
from django_sift.models import FieldConfig
from sift import indexing
from tests.helpers import added_field
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

FIELDS = "/admin/django_sift/searchindex/testapp.article/fields/"


@pytest.fixture(autouse=True)
def fresh():
    configuration.loader.invalidate()
    yield
    configuration.loader.invalidate()


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "admin@example.com", "x"))
    return client


def test_recipes_fit_the_field():
    title = ArticleIndex.get_field("title")
    category = ArticleIndex.get_field("category")
    assert {r.name for r in variants.recipes_for(title)} >= {
        "exact",
        "typing",
        "language",
    }
    assert "words" not in {r.name for r in variants.recipes_for(title)}
    assert "words" in {r.name for r in variants.recipes_for(category)}
    assert "language" not in {r.name for r in variants.recipes_for(category)}
    assert not variants.recipes_for(ArticleIndex.get_field("views"))


def test_a_variant_is_added_filled_and_searched(admin_client, settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Copper kettle", category="kitchen")
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert "Add a variant" in page and "As you type" in page
    response = admin_client.post(
        FIELDS + "title/", {"action": "add_variant", "recipe": "exact"}
    )
    assert response["Location"].endswith("/fields/title_exact/")
    row = FieldConfig.objects.get(name="title_exact")
    assert (row.origin, row.variant_of, row.type) == ("variant", "title", "keyword")
    assert row.sortable and row.filterable and not row.searchable
    configuration.loader.invalidate()
    exact = ArticleIndex.get_fields()["title_exact"]
    assert exact.variant_of == "title"
    indexing.update(ArticleIndex)
    found = ArticleIndex.search().filter(title_exact="Copper kettle").execute()
    assert found.total == 1
    sloppy = ArticleIndex.search().filter(title_exact="  COPPER   kettle").execute()
    assert sloppy.total == 1, "exactly, case and spacing aside"
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert (
        'href="/admin/django_sift/searchindex/testapp.article/fields/title_exact/"'
        in page
    )
    variant_page = admin_client.get(FIELDS + "title_exact/").content.decode()
    assert "A variant of title" in variant_page


def test_variants_are_refused_with_the_reason(admin_client):
    with pytest.raises(changes.ChangeError, match="Pick a language"):
        changes.add_variant(ArticleIndex, "title", "language")
    changes.add_variant(ArticleIndex, "title", "language", language="nl")
    assert FieldConfig.objects.get(name="title_nl").language == "nl"
    configuration.loader.invalidate()
    with pytest.raises(changes.ChangeError, match="itself a variant of title"):
        changes.add_variant(ArticleIndex, "title_nl", "exact")
    with pytest.raises(changes.ChangeError, match="already has a field"):
        changes.add_variant(ArticleIndex, "body", "exact", name="title_nl")
    with pytest.raises(changes.ChangeError, match="can't have a words variant"):
        changes.add_variant(ArticleIndex, "title", "words")
    page = admin_client.post(
        FIELDS + "title/", {"action": "add_variant", "recipe": "language"}
    ).content.decode()
    assert "Pick a language" in page


def test_a_variant_of_an_added_field_and_when_its_field_goes():
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    configuration.loader.invalidate()
    changes.add_variant(ArticleIndex, "size", "words")
    configuration.loader.invalidate()
    assert ArticleIndex.get_fields()["size_words"].variant_of == "size"
    FieldConfig.objects.filter(name="size").delete()
    configuration.loader.invalidate()
    assert "size_words" not in ArticleIndex.get_fields(), "left out, not breaking"
    notices = configuration.notices(ArticleIndex)
    assert any(n.subject == "size_words" and "is gone" in n.message for n in notices)


def test_the_assistant_adds_variants():
    result = mcp_tools.add_variant("testapp.article", "title", "typing")
    assert result["field"]["name"] == "title_typing"
    assert FieldConfig.objects.get(name="title_typing").analyzer_preset == (
        "search_as_you_type"
    )


def test_the_field_list_says_what_a_variant_is_of(admin_client):
    changes.add_variant(ArticleIndex, "title", "exact")
    configuration.loader.invalidate()
    assert "variant of title" in admin_client.get(FIELDS).content.decode()
