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
    assert "Extra ways to match this field" in page and "Add a way to match" in page
    assert "Sort A to Z, filter exactly" in page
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
    assert "an extra way to match" in variant_page and FIELDS + "title/" in variant_page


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


def test_without_analyzers_recipes_that_need_them_arent_offered(
    without_analyzers, admin_client
):
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert 'value="exact"' in page
    assert 'name="recipe" value="language"' in page
    for needing in ("typing", "names"):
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
    assert "an extra way to match Title" in admin_client.get(FIELDS).content.decode()


@pytest.fixture
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Café Crème", category="dev", views=1)
    Article.objects.create(title="Desk Lamp", category="home", views=1)
    indexing.update(ArticleIndex)


def test_recipes_show_what_they_store_for_the_fields_values(articles, admin_client):
    page = admin_client.get(FIELDS + "title/").content.decode()
    assert "Try each on this field's values" in page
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


def test_a_code_is_set_up_to_match_however_its_typed(admin_client, settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Desk lamp", category="AB-12/3")
    Article.objects.create(title="Floor lamp", category="AB-13/1")
    Article.objects.create(title="Rug", category="CD-1")
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "Match however it's typed" in page and "?variant=whole" in page
    offered = admin_client.get(FIELDS + "category/?variant=whole").content.decode()
    assert 'value="whole" data-type="keyword"' in offered
    assert "Ignore when comparing" in offered and "In the search box" in offered
    response = admin_client.post(
        FIELDS + "category/",
        {
            "action": "add_variant",
            "recipe": "whole",
            "variant-clean-lowercase": "yes",
            "variant-clean-remove": "yes",
            "variant-clean-characters": " -/",
            "variant-search-search": "yes",
            "variant-search-match": "prefix",
            "variant-search-boost": "10",
        },
    )
    assert response["Location"].endswith("/fields/category_match/")
    row = FieldConfig.objects.get(name="category_match")
    assert row.normalizer == ["lowercase", {"remove": " -/"}]
    assert row.label == "Category, as typed" and row.searchable
    configuration.loader.invalidate()
    entries = ArticleIndex.get_profiles()["main"].entries
    assert ("category_match", "prefix", 10.0) in {
        (e.name, e.match.value, e.boost) for e in entries
    }
    assert "title" in {e.name for e in entries}, "the other fields stay"
    indexing.update(ArticleIndex)
    found = ArticleIndex.search("ab 12-3").execute()
    assert [hit.doc.title for hit in found] == ["Desk lamp"]
    typed = ArticleIndex.search().query("ab1", prefix_last=True).execute()
    assert {hit.doc.title for hit in typed} == {"Desk lamp", "Floor lamp"}
    page = admin_client.get(FIELDS + "category/").content.decode()
    assert "The search box finds it through “Category, as typed”" in page


def test_an_added_keyword_fields_cleaning_is_saved_and_previewed(admin_client):
    Article.objects.create(title="Desk lamp", category="AB-12/3")
    changes.add_variant(ArticleIndex, "category", "whole")
    configuration.loader.invalidate()
    indexing.update(ArticleIndex)
    page = admin_client.get(FIELDS + "category_match/").content.decode()
    assert "What doesn't matter" in page
    assert "Value groups" not in page, "not for a variant visitors don't see"
    shown = admin_client.post(
        FIELDS + "category_match/cleaning/",
        {
            "prefix": "clean",
            "clean-lowercase": "yes",
            "clean-remove": "yes",
            "clean-characters": "-/",
            "try": "AB-12",
        },
    ).content.decode()
    assert "ab123" in shown and "starts with it" in shown
    assert "is compared as" in shown
    refused = admin_client.post(
        FIELDS + "category_match/cleaning/",
        {"prefix": "clean", "clean-remove": "yes", "clean-characters": ""},
    ).content.decode()
    assert "Type the characters to leave out" in refused
    admin_client.post(
        FIELDS + "category_match/",
        {
            "searchable": "yes",
            "filterable": "yes",
            "clean-remove": "yes",
            "clean-characters": "-",
        },
    )
    assert FieldConfig.objects.get(name="category_match").normalizer == [
        {"remove": "-"}
    ]
