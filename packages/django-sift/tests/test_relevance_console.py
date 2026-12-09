"""The console's Relevance section: what searches read, synonyms and
stopwords edited in place, and trying what a search becomes."""

from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift.configuration import rewrites
from django_sift.models import SearchProfile, StopwordList, SynonymRule

pytestmark = pytest.mark.django_db

PAGE = "/admin/django_sift/searchindex/testapp.article/relevance/"


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "admin@example.com", "x"))
    return client


@pytest.fixture(autouse=True)
def fresh_rules():
    yield
    rewrites.loader.invalidate()


def rule_form(rule: str, scope: str = "index", prefix: str = "new", **extra) -> dict:
    return {
        f"{prefix}-rule": rule,
        f"{prefix}-scope": scope,
        f"{prefix}-note": "",
        "action": "save",
        **extra,
    }


def test_the_page_shows_the_fields_text_search_reads_with_their_weights(
    admin_client,
):
    page = admin_client.get(PAGE).content.decode()
    assert "Field importance" in page and ">Title</span>" in page
    assert 'name="weights-0-boost"' in page
    assert PROFILES + "main/" in page, "matching is fine-tuned on the profile's page"


def weights(*rows) -> dict:
    data = entries(*rows)
    return {key.replace("entries-", "weights-"): value for key, value in data.items()}


def test_weights_saved_on_the_page_become_the_main_search(admin_client):
    data = weights(("title", 2.5, "words"), ("body", "1,5", "words"))
    response = admin_client.post(PAGE, {**data, "action": "weights"})
    assert response.status_code == 302
    profile = SearchProfile.objects.get(key="main")
    assert [(f.field, f.boost) for f in profile.fields.all()] == [
        ("title", 2.5),
        ("body", 1.5),
    ], "a decimal comma is read too"


def test_keyword_fields_match_their_exact_value_or_its_start(admin_client):
    from django_sift import configuration
    from django_sift.configuration import changes
    from tests.testapp.sift import ArticleIndex

    changes.add_variant(ArticleIndex, "category", "whole")
    configuration.loader.invalidate()
    data = weights(("title", 3, "words"), ("category_match", 10, "prefix"))
    admin_client.post(PAGE, {**data, "action": "weights"})
    page = admin_client.get(PAGE).content.decode()
    assert "Start of the value" in page and "Exact value" in page
    assert '"keywords": ["category_match"]' in page.replace("&quot;", '"')
    editor = admin_client.get(PROFILES + "main/").content.decode()
    chosen = editor.index('value="prefix" selected>Start of the value')
    select = editor[
        editor.rindex("<select", 0, chosen) : editor.index("</select>", chosen)
    ]
    assert "Exact value" in select and "Its words" not in select
    configuration.loader.invalidate()


def test_a_removed_weight_leaves_the_main_search(admin_client):
    data = weights(("title", 2, "words"), ("body", 1, "words"))
    data["weights-1-DELETE"] = "on"
    admin_client.post(PAGE, {**data, "action": "weights"})
    profile = SearchProfile.objects.get(key="main")
    assert [f.field for f in profile.fields.all()] == ["title"]


def test_rules_are_added_edited_turned_off_and_deleted(admin_client):
    admin_client.post(PAGE, rule_form("tv, television"))
    admin_client.post(PAGE, rule_form("couch => sofa", scope="all"))
    couch, tv = SynonymRule.objects.order_by("rule")
    assert (tv.rule, tv.index_name) == ("tv, television", "testapp.article")
    assert (couch.rule, couch.index_name) == ("couch => sofa", "")
    page = admin_client.get(PAGE, {"tab": "synonyms"}).content.decode()
    assert '<span class="sift-word">couch</span><span class="sift-word-arrow"' in page
    assert "All search indexes" in page
    admin_client.post(
        PAGE, rule_form("tv, television, telly", prefix=f"rule-{tv.pk}", pk=tv.pk)
    )
    tv.refresh_from_db()
    assert tv.rule == "tv, television, telly"
    admin_client.post(PAGE, {"action": "toggle", "pk": tv.pk})
    tv.refresh_from_db()
    assert not tv.enabled
    admin_client.post(PAGE, {"action": "delete", "pk": tv.pk})
    assert not SynonymRule.objects.filter(pk=tv.pk).exists()


def test_a_bad_rule_is_shown_with_its_error(admin_client):
    response = admin_client.post(PAGE, rule_form("=> sofa"))
    assert response.status_code == 200
    assert "errorlist" in response.content.decode()
    assert not SynonymRule.objects.exists()


def test_trying_a_search_says_what_it_becomes(admin_client):
    SynonymRule.objects.create(index_name="testapp.article", rule="couch => sofa")
    StopwordList.objects.create(index_name="testapp.article", words="the, for")
    rewrites.loader.invalidate()
    page = admin_client.get(PAGE, {"try": "couch for the garden"}).content.decode()
    assert "“couch” also finds sofa" in page
    assert "Ignored words: for, the" in page


def test_stopwords_are_saved_and_cleared(admin_client):
    admin_client.post(PAGE, {"action": "stopwords", "words": "the a of"})
    assert StopwordList.objects.get().words == "the a of"
    admin_client.post(PAGE, {"action": "stopwords", "words": ""})
    assert not StopwordList.objects.exists()


def test_a_rule_can_be_started_from_a_link(admin_client):
    page = admin_client.get(PAGE, {"rule": "couch, "}).content.decode()
    assert 'value="couch, "' in page


def test_editing_needs_permission():
    user = User.objects.create_user("viewer", is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client = Client()
    client.force_login(user)
    page = client.get(PAGE).content.decode()
    assert "Add a rule" not in page and "Save stopwords" not in page
    assert client.post(PAGE, rule_form("a, b")).status_code == 403
    assert client.post(PAGE, {"action": "stopwords", "words": "a"}).status_code == 403


PROFILES = PAGE + "profiles/"


def entries(*rows, extra: dict | None = None) -> dict:
    data = {
        "entries-TOTAL_FORMS": str(len(rows)),
        "entries-INITIAL_FORMS": "0",
        "entries-MIN_NUM_FORMS": "0",
        "entries-MAX_NUM_FORMS": "1000",
        "action": "save",
    }
    for n, (field, boost, match) in enumerate(rows):
        data |= {
            f"entries-{n}-field": field,
            f"entries-{n}-boost": str(boost),
            f"entries-{n}-match": match,
        }
    return data | (extra or {})


@pytest.fixture
def articles(settings):
    from python_sift import indexing
    from tests.testapp.models import Article

    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Gardening", body="Kettles for tea", category="home")
    Article.objects.create(title="Kettle reviews", body="Pots", category="home")
    indexing.update(_index())


def _index():
    from tests.testapp.sift import ArticleIndex

    return ArticleIndex


def test_editing_the_main_profile_changes_what_text_search_reads(
    admin_client, articles
):
    from django_sift import configuration

    page = admin_client.get(PAGE, {"tab": "advanced"}).content.decode()
    assert PROFILES + "autocomplete/" in page and "New kind of search" in page
    form = admin_client.get(PROFILES + "main/").content.decode()
    assert 'value="title" selected' in form, "starts from the code's profile"
    admin_client.post(PROFILES + "main/", entries(("body", 5, "words")))
    configuration.loader.invalidate()
    profile = SearchProfile.objects.get(key="main")
    assert [(f.field, f.boost) for f in profile.fields.all()] == [("body", 5.0)]
    main = _index().get_profiles()["main"]
    assert [e.name for e in main.entries] == ["body"]
    found = _index().search().query("kettles").execute()
    assert [hit.doc.title for hit in found.hits] == ["Gardening"], (
        "only the body is read"
    )
    admin_client.post(PROFILES + "main/", {"action": "reset"})
    configuration.loader.invalidate()
    assert not SearchProfile.objects.exists()
    assert [e.name for e in _index().get_profiles()["main"].entries] == [
        "title",
        "body",
    ]


def test_a_profile_says_how_many_words_a_result_needs(admin_client, articles):
    from django_sift import configuration

    form = admin_client.get(PROFILES + "main/").content.decode()
    assert "Words a result needs" in form and "All but one of them" in form
    data = entries(("title", 1, "words"), ("body", 1, "words"))
    admin_client.post(PROFILES + "main/", {**data, "words": "all", "relax": "yes"})
    configuration.loader.invalidate()
    profile = SearchProfile.objects.get(key="main")
    assert (profile.words, profile.relax) == ("all", True)
    main = _index().get_profiles()["main"]
    assert (main.words, main.relax) == ("all", True)
    # "castle" is nowhere: every word is needed, so it's left out again.
    found = _index().search().query("kettle reviews castle").execute()
    assert [hit.doc.title for hit in found.hits] == ["Kettle reviews"]
    # Changing the weights on the Ranking page keeps them.
    admin_client.post(PAGE, {**weights(("title", 2, "words")), "action": "weights"})
    profile.refresh_from_db()
    assert (profile.words, profile.relax) == ("all", True)


def test_the_comparison_reads_the_words_a_result_needs(admin_client, articles):
    data = entries(
        ("title", 1, "words"),
        ("body", 1, "words"),
        extra={"try": "kettle pots", "profile_key": "main", "words": "all"},
    )
    page = admin_client.post(PROFILES + "preview/", data).content.decode()
    after = page[page.index("With your changes") :]
    assert "Kettle reviews" in after and "Gardening" not in after


def test_a_profile_only_reads_searchable_fields(admin_client):
    response = admin_client.post(PROFILES + "main/", entries(("category", 1, "words")))
    assert (
        "category" in response.content.decode()
        and "errorlist" in response.content.decode()
    )
    assert not SearchProfile.objects.exists()


def test_a_new_kind_of_search(admin_client):
    admin_client.post(
        PROFILES + "new/",
        entries(
            ("title", 2, "prefix"), extra={"key": "titles", "label": "Titles only"}
        ),
    )
    profile = SearchProfile.objects.get(key="titles")
    assert profile.label == "Titles only"
    assert profile.fields.get().match == "prefix"


def test_the_comparison_shows_results_before_and_after(admin_client, articles):
    page = admin_client.post(
        PROFILES + "preview/",
        entries(("body", 1, "words"), extra={"try": "kettles", "profile_key": "main"}),
    ).content.decode()
    assert "As saved" in page and "With your changes" in page
    after = page[page.index("With your changes") :]
    assert "Gardening" in after and "Kettle reviews" not in after


def test_editing_profiles_needs_permission():
    user = User.objects.create_user("viewer", is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client = Client()
    client.force_login(user)
    assert client.get(PROFILES + "main/").status_code == 200
    assert (
        client.post(PROFILES + "main/", entries(("title", 1, "words"))).status_code
        == 403
    )


def test_a_share_of_the_words_is_offered_only_where_an_engine_counts_them():
    from django import forms

    from django_sift.console.capabilities import Capabilities
    from django_sift.console.relevance import ProfileMetaForm
    from python_sift.backends.base.features import Feature

    def offered(can, saved="any"):
        words = ProfileMetaForm(initial={"words": saved}, can=can).fields["words"]
        assert isinstance(words, forms.ChoiceField)
        return [value for value, _label in list(words.choices)]  # ty: ignore[invalid-argument-type]

    counting = Capabilities(features=frozenset({Feature.TEXT_MINIMUM_MATCH}))
    assert offered(counting) == ["any", "all", "all_but_one", "most"]
    assert offered(Capabilities()) == ["any", "all"]
    assert offered(Capabilities(), saved="most") == ["any", "all", "most"]


def test_the_typos_tab_sets_which_typos_searches_forgive(admin_client, articles):
    from django.test import TestCase

    from django_sift.models import TypoRules
    from python_sift.query.nodes import Fuzzy

    def found(text):
        title = _index().title.boosted(1)
        hits = _index().search(Fuzzy(text, fields=(title,))).execute().hits
        return [hit.doc.title for hit in hits]

    tab = admin_client.get(PAGE, {"tab": "typos"}).content.decode()
    assert "Letters before one typo" in tab and "Words kept exact" in tab
    assert "Not set yet" in tab and "forgives one typo from 3 letters" in tab
    # "kettel" has six letters and one typo of "kettle".
    assert found("kettel") == ["Kettle reviews"]
    typos = {"action": "typos", "one_from": "7", "two_from": "", "numbers": "no"}
    with TestCase.captureOnCommitCallbacks(execute=True):
        response = admin_client.post(PAGE, {**typos, "exact": "IKEA, Bosch"})
    assert response.status_code == 302
    rules = TypoRules.objects.get()
    assert (rules.one_from, rules.two_from, rules.exact_words()) == (
        7,
        None,
        ["bosch", "ikea"],
    )
    assert found("kettel") == [], "six letters are too few for a typo now"
    assert "Changed here" in admin_client.get(PAGE, {"tab": "typos"}).content.decode()
    with TestCase.captureOnCommitCallbacks(execute=True):
        admin_client.post(PAGE, {"action": "typos_reset"})
    assert not TypoRules.objects.exists()
    assert found("kettel") == ["Kettle reviews"]


def test_two_typos_need_more_letters_than_one(admin_client):
    from django_sift.models import TypoRules

    response = admin_client.post(
        PAGE, {"action": "typos", "one_from": "5", "two_from": "4", "numbers": "no"}
    )
    assert "Two typos need more letters than one." in response.content.decode()
    assert not TypoRules.objects.exists()


def test_typo_rules_need_permission():
    user = User.objects.create_user("viewer2", is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client = Client()
    client.force_login(user)
    response = client.post(PAGE, {"action": "typos", "one_from": "3"})
    assert response.status_code == 403
