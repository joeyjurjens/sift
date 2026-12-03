"""The console's Relevance section: what searches read, synonyms and
stopwords edited in place, and trying what a search becomes."""

from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift import rewrites
from django_sift.models import StopwordList, SynonymRule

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


def test_the_page_shows_what_searches_read(admin_client):
    page = admin_client.get(PAGE).content.decode()
    assert "Text search" in page and "title" in page
    assert "/fields/title/" in page, "weights are changed on the field's page"


def test_rules_are_added_edited_turned_off_and_deleted(admin_client):
    admin_client.post(PAGE, rule_form("tv, television"))
    admin_client.post(PAGE, rule_form("couch => sofa", scope="all"))
    couch, tv = SynonymRule.objects.order_by("rule")
    assert (tv.rule, tv.index_name) == ("tv, television", "testapp.article")
    assert (couch.rule, couch.index_name) == ("couch => sofa", "")
    page = admin_client.get(PAGE).content.decode()
    assert "“couch” → sofa" in page and "every index" in page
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
    assert "Left out as stopwords: for, the" in page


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
