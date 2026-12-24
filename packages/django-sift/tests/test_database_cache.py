"""Django's database cache as the coordination cache: async views and
searches read it off the event loop, where Django refuses database access."""

import asyncio
from typing import Any

from django.core.cache import caches
from django.core.management import call_command
from django.test import AsyncClient

import pytest

from django_sift import configuration, throttling
from django_sift.configuration import loading, rewrites
from django_sift.models import SynonymRule
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db(transaction=True)

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"


@pytest.fixture(autouse=True)
def database_cache(settings, monkeypatch):
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "sift_test_cache",
        }
    }
    settings.SEARCH_INDEXING = {"mode": "off"}
    settings.SEARCH_BACKENDS = {
        "default": {**settings.SEARCH_BACKENDS["default"], "CACHE": {"TIMEOUT": 60}},
        "secondary": settings.SEARCH_BACKENDS["secondary"],
    }
    call_command("createcachetable", verbosity=0)
    caches["default"].clear()
    # Every read asks the cache for the version, as one a second later does.
    monkeypatch.setattr(loading, "CHECK_INTERVAL", 0)
    Article.objects.create(title="Django search", category="dev")
    indexing.update(ArticleIndex)
    yield
    configuration.loader.forget()
    rewrites.loader.forget()


@pytest.mark.parametrize(
    "url",
    [
        "/async/search/?q=django",
        "/async/search.json?q=django",
        "/async/search/?q=django&sift_typing=1",
        "/async/autocomplete/?q=dja",
        "/async/facet-values/?sift_facet=category&sift_facet_q=de",
    ],
)
def test_async_views_work(settings, url):
    settings.SEARCH_THROTTLE = {"search": "100/min", "autocomplete": "100/min"}

    async def get():
        client = AsyncClient(headers={"user-agent": BROWSER})
        return [await client.get(url) for _ in range(2)]

    assert [answer.status_code for answer in asyncio.run(get())] == [200, 200]


def test_async_beacons_work(settings):
    settings.SEARCH_THROTTLE = {"click": "100/min"}

    async def post():
        client = AsyncClient(headers={"user-agent": BROWSER})
        await client.get("/async/search/?q=django")
        return await client.post(
            "/async/search/?q=django", {"sift_click": "1", "sift_hit": "1"}
        )

    assert asyncio.run(post()).status_code == 204


def test_an_async_search_follows_rules_another_process_changed():
    async def total() -> int:
        return (await ArticleIndex.search("framework").aexecute()).total

    async def built_on_the_loop() -> int:
        # A search made on the event loop reads the admin's settings there.
        ArticleIndex.get_fields()
        return await total()

    assert asyncio.run(built_on_the_loop()) == 0
    SynonymRule.objects.create(index_name="testapp.article", rule="framework, django")
    assert asyncio.run(built_on_the_loop()) == 1


def test_the_loop_waits_for_a_thread_only_where_django_insists(settings, monkeypatch):
    threads = []
    original = loading.off_the_loop

    def counted(work):
        threads.append(work)
        return original(work)

    monkeypatch.setattr(loading, "off_the_loop", counted)

    async def read():
        ArticleIndex.get_fields()
        threads.clear()
        ArticleIndex.get_fields()

    asyncio.run(read())
    assert len(threads) == 1
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    asyncio.run(read())
    assert threads == []


@pytest.mark.parametrize("asynchronous", [False, True])
def test_requests_are_counted_for_the_whole_window(
    settings, monkeypatch, rf, asynchronous
):
    """Caches without a counter of their own keep a raised value for their
    default time, not the time it was first given."""
    settings.SEARCH_THROTTLE = {"search": "2/h"}
    kept = []
    cache: Any = caches["default"]
    write = type(cache)._base_set

    def noted(self, mode, key, value, timeout=300):
        kept.append(timeout)
        return write(self, mode, key, value, timeout)

    monkeypatch.setattr(type(cache), "_base_set", noted)

    def count():
        if asynchronous:
            return asyncio.run(throttling.acheck("search", rf.get("/")))
        return throttling.check("search", rf.get("/"))

    assert [count() is None for _ in range(3)] == [True, True, False]
    assert set(kept) == {3601}


def test_an_async_view_tells_logged_in_visitors_apart(settings, django_user_model):
    """Who's asking is read from the session, in the database."""
    settings.SEARCH_THROTTLE = {"search": "1/h"}
    users = [django_user_model.objects.create_user(name) for name in ("ann", "bo")]

    async def statuses():
        found = []
        for user in users:
            client = AsyncClient(headers={"user-agent": BROWSER})
            await client.aforce_login(user)
            for _ in range(2):
                found.append((await client.get("/async/search/?q=django")).status_code)
        return found

    assert asyncio.run(statuses()) == [200, 429, 200, 429]
