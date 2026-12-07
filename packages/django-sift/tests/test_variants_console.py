"""Variants the admin adds: a field's value stored another way, from a
recipe, filled when indexing and read by search profiles."""

from django.contrib.auth.models import User
from django.test import Client

import pytest

from django_sift import configuration
from django_sift.configuration import changes, drift, variants
from django_sift.models import FieldConfig
from python_sift import indexing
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
    assert "Add a variant" in page and "Exact value" in page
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
    assert "a variant of" in variant_page and FIELDS + "title/" in variant_page


def test_variants_are_refused_with_the_reason():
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


def test_only_recipes_the_engines_can_do_are_offered(analyzing, admin_client):
    shown = admin_client.get(FIELDS + "title/").content.decode()
    assert 'name="recipe" value="typing"' in shown, "analyzers apply"
    assert 'name="recipe" value="language"' not in shown, (
        "no engine reads text by language"
    )
    assert 'id="sift-variant-language"' not in shown
    refused = admin_client.post(
        FIELDS + "title/", {"action": "add_variant", "recipe": "language"}
    ).content.decode()
    assert "Pick one of the recipes shown" in refused
    assert not FieldConfig.objects.exists()


def test_without_analyzers_recipes_that_need_them_arent_offered(admin_client):
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert 'value="exact"' in page
    for needing in ("typing", "names", "codes", "language"):
        assert f'name="recipe" value="{needing}"' not in page


def test_a_variant_of_an_added_field_and_when_its_field_goes():
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    configuration.loader.invalidate()
    changes.add_variant(ArticleIndex, "size", "words")
    configuration.loader.invalidate()
    assert ArticleIndex.get_fields()["size_words"].variant_of == "size"
    FieldConfig.objects.filter(name="size").delete()
    configuration.loader.invalidate()
    assert "size_words" not in ArticleIndex.get_fields(), "left out, not breaking"
    notices = drift.notices(ArticleIndex)
    assert any(n.subject == "size_words" and "is gone" in n.message for n in notices)


def test_the_field_list_says_what_a_variant_is_of(admin_client):
    changes.add_variant(ArticleIndex, "title", "exact")
    configuration.loader.invalidate()
    assert "variant of title" in admin_client.get(FIELDS).content.decode()


@pytest.fixture
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Café Crème", category="dev", views=1)
    Article.objects.create(title="Desk Lamp", category="home", views=1)
    indexing.update(ArticleIndex)


def test_recipes_show_what_they_store_for_the_fields_values(articles, admin_client):
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert "What each would store for this field" in page
    assert '<code class="sift-token">cafe creme</code>' in page, "exact, normalized"
    tried = admin_client.post(FIELDS + "title/variants/", {"q": "CAFE crème"})
    assert (
        '<code class="sift-token sift-token-met">cafe creme</code>'
        in tried.content.decode()
    )


def test_recipes_show_engine_tokens_where_analyzers_apply(
    articles, analyzing, admin_client
):
    indexing.update(ArticleIndex)  # new backends, an empty memory engine
    tried = admin_client.post(FIELDS + "title/variants/", {"q": "desk"})
    html = tried.content.decode()
    assert '<code class="sift-token sift-token-met">desk</code>' in html
    assert "found" in html


def test_a_variant_is_put_in_the_as_you_type_search(articles, admin_client):
    changes.add_variant(ArticleIndex, "title", "typing")
    configuration.loader.invalidate()
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert "Use in “As you type”" in page
    admin_client.post(
        FIELDS + "title/", {"action": "use_typing", "variant": "title_typing"}
    )
    configuration.loader.invalidate()
    entries = ArticleIndex.get_profiles()["autocomplete"].entries
    assert ("title_typing", "prefix") in {(e.name, e.match.value) for e in entries}
    assert len(entries) > 1, "what it read before stays"
    assert "in “As you type”" in admin_client.get(FIELDS + "title/").content.decode()
    with pytest.raises(changes.ChangeError, match="already reads"):
        changes.add_to_profile(ArticleIndex, "autocomplete", "title_typing")
