"""What searches lead to: a click remembered, a purchase credited to it."""

import time
from decimal import Decimal

from django.contrib.sessions.backends.db import SessionStore
from django.test import Client, RequestFactory

import pytest

from django_sift.analytics import conversions
from django_sift.models import SearchConversion
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    found = [
        Article.objects.create(title=f"Search tips {n}", category="dev")
        for n in range(3)
    ]
    indexing.update(ArticleIndex)
    return found


@pytest.fixture(autouse=True)
def enabled(settings):
    settings.SEARCH_ANALYTICS = {"enabled": True}


def clicked(article, query="search tips"):
    """A visitor who searched ``query`` and clicked ``article``; their request."""
    client = Client()
    client.get("/search.json", {"q": query})
    client.post(
        f"/search/?q={query.replace(' ', '+')}",
        {"sift_click": "2", "sift_hit": str(article.pk)},
    )
    request = RequestFactory().get("/checkout/")
    request.session = SessionStore(client.session.session_key)
    return request


def counted():
    return {
        (row.query, row.kind): (row.count, row.value)
        for row in SearchConversion.objects.all()
    }


def test_a_purchase_counts_for_the_search_that_led_to_it(articles):
    request = clicked(articles[1])
    assert conversions.record(request, articles[1], "purchase", value="19.95")
    assert counted() == {("search tips", "purchase"): (1, Decimal("19.95"))}


def test_each_kind_counts_once_per_click(articles):
    request = clicked(articles[1])
    assert conversions.record(request, articles[1], "add_to_cart")
    assert not conversions.record(request, articles[1], "add_to_cart")
    assert conversions.record(request, articles[1], "purchase")
    assert counted() == {
        ("search tips", "add_to_cart"): (1, Decimal(0)),
        ("search tips", "purchase"): (1, Decimal(0)),
    }


def test_only_what_came_from_search_counts(articles):
    request = clicked(articles[1])
    assert not conversions.record(request, articles[0], "purchase")
    stranger = RequestFactory().get("/checkout/")
    stranger.session = SessionStore()
    assert not conversions.record(stranger, articles[1], "purchase")
    assert counted() == {}


def test_the_latest_search_gets_the_credit(articles):
    request = clicked(articles[1], "search tips")
    session = request.session
    client = Client()
    client.cookies["sessionid"] = session.session_key
    client.get("/search.json", {"q": "tips"})
    client.post("/search/?q=tips", {"sift_click": "1", "sift_hit": str(articles[1].pk)})
    request.session = SessionStore(session.session_key)
    assert conversions.record(request, articles[1], "purchase")
    assert counted() == {("tips", "purchase"): (1, Decimal(0))}


def test_clicks_older_than_the_window_dont_count(articles, settings):
    request = clicked(articles[1])
    stored = request.session[conversions.SESSION_KEY]
    stored[0]["t"] = int(time.time()) - 25 * 3600
    request.session[conversions.SESSION_KEY] = stored
    assert not conversions.record(request, articles[1], "purchase")
    settings.SEARCH_ANALYTICS = {"enabled": True, "attribution_hours": 48}
    assert conversions.record(request, articles[1], "purchase")


def test_a_document_id_needs_its_index(articles):
    request = clicked(articles[2])
    with pytest.raises(TypeError):
        conversions.record(request, str(articles[2].pk), "purchase")
    assert conversions.record(
        request, str(articles[2].pk), "signup", index=ArticleIndex
    )


def test_a_button_on_a_result_counts_at_once(articles):
    client = Client(enforce_csrf_checks=True)
    client.get("/search.json", {"q": "search tips"})
    beacon = {"sift_click": "1", "sift_hit": "1", "sift_convert": "add_to_cart"}
    assert client.post("/search/?q=search+tips", beacon).status_code == 204
    assert counted() == {("search tips", "add_to_cart"): (1, Decimal(0))}


def test_beacons_only_send_the_kinds_allowed(articles, settings):
    client = Client()
    client.get("/search.json", {"q": "search tips"})
    beacon = {"sift_click": "1", "sift_hit": "1", "sift_convert": "purchase"}
    client.post("/search/?q=search+tips", beacon)
    client.post("/search/?q=never+searched", {**beacon, "sift_convert": "add_to_cart"})
    assert counted() == {}, "no purchase from a beacon; no rows for made-up searches"


def test_off_until_enabled(articles, settings):
    request = clicked(articles[1])
    settings.SEARCH_ANALYTICS = {}
    assert not conversions.record(request, articles[1], "purchase")


def test_insights_show_what_searches_lead_to(articles, admin_client):
    request = clicked(articles[1])
    conversions.record(request, articles[1], "purchase", value=40)
    page = admin_client.get(
        "/admin/django_sift/searchindex/testapp.article/insights/"
    ).content.decode()
    assert "What searches lead to" in page
    assert "1 purchase" in page and "40.00" in page


def test_an_index_named_by_its_name_credits_a_model_instance(articles):
    request = clicked(articles[1])
    assert conversions.record(request, articles[1], "purchase", index="testapp.article")
    assert counted() == {("search tips", "purchase"): (1, Decimal(0))}


def test_a_document_id_with_an_index_name_is_credited(articles):
    request = clicked(articles[1])
    assert conversions.record(
        request, str(articles[1].pk), "purchase", index="testapp.article"
    )
