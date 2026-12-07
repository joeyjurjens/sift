"""Scoping searches per user in the views, and the protections that apply
without each view having to remember them (throttling)."""

from typing import Any

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import Client

import pytest

from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Public search notes", category="dev", views=10)
    Article.objects.create(title="Secret search plans", category="internal", views=10)
    indexing.update(ArticleIndex)


class HideInternal:
    """Scoping as a project writes it: in the views, shared with a mixin."""

    request: Any

    def get_base_search(self):
        search = super().get_base_search()  # ty: ignore[missing-attribute]
        if self.request.user.is_staff:
            return search
        return search.exclude(ArticleIndex.category == "internal")


class TestScopingInViews:
    """Views scope searches in get_base_search(); a mixin shares it between a
    page and its JSON, autocomplete and API views."""

    def views(self):
        from django_sift.contrib.drf import SearchAPIView
        from tests.testapp import api, views

        class Page(HideInternal, views.ArticleSearchView):
            pass

        class Json(HideInternal, views.ArticleSearchJsonView):
            pass

        class Suggest(HideInternal, views.ArticleAutocomplete):
            pass

        class Api(HideInternal, api.ArticleSearchAPI):
            pass

        assert issubclass(Api, SearchAPIView)
        return [Page, Json, Suggest, Api]

    def get(self, view, params, user=None):
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory

        request = RequestFactory().get("/", params)
        request.user = user or AnonymousUser()
        response = view.as_view()(request)
        if hasattr(response, "render"):
            response.render()
        return response.content.decode()

    def test_each_view_applies_its_scope(self):
        page, json, suggest, api = self.views()
        for view, params in [
            (page, {"q": "search"}),
            (json, {"q": "search"}),
            (suggest, {"q": "sea"}),
            (api, {"q": "search"}),
        ]:
            body = self.get(view, params)
            assert "Public" in body and "Secret" not in body, view

    def test_staff_see_everything(self):
        _page, json, _suggest, _api = self.views()
        staff = User.objects.create_user("staff", is_staff=True)
        assert "Secret" in self.get(json, {"q": "search"}, staff)

    def test_unscoped_views_find_everything(self):
        assert "Secret" in Client().get("/search.json?q=search").content.decode()

    def test_a_drf_viewsets_queryset_scopes_its_search_filter(self):
        from tests.testapp import api

        class Scoped(api.ArticleViewSet):
            def get_queryset(self):
                return super().get_queryset().exclude(category="internal")

        from rest_framework.test import APIRequestFactory

        request = APIRequestFactory().get("/", {"q": "search"})
        response = Scoped.as_view({"get": "list"})(request)
        response.render()
        body = response.content.decode()
        assert "Public" in body and "Secret" not in body

    def test_search_params_narrow_a_scoped_search(self):
        import python_sift as sift

        class Params(sift.SearchParams):
            q = sift.params.Query()

            class Meta:
                index = ArticleIndex

        scoped = ArticleIndex.search().exclude(ArticleIndex.category == "internal")
        found = Params.parse({"q": "search"}).search(scoped).execute()
        assert [hit.doc.title for hit in found] == ["Public search notes"]


class TestThrottling:
    @pytest.fixture(autouse=True)
    def clear(self):
        cache.clear()

    def test_throttling_is_off_until_configured(self):
        client = Client()
        assert all(
            client.get("/autocomplete/?q=sea").status_code == 200 for _ in range(30)
        )

    @pytest.mark.parametrize(
        ("url", "scope"),
        [
            ("/search/?q=search", "search"),
            ("/search.json?q=search", "search"),
            ("/async/search.json?q=search", "search"),
            ("/autocomplete/?q=sea", "autocomplete"),
        ],
    )
    def test_over_the_limit_is_429(self, settings, url, scope):
        settings.SEARCH_THROTTLE = {scope: "3/min"}
        client = Client()
        codes = [client.get(url).status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        assert int(client.get(url)["Retry-After"]) >= 1

    def test_the_search_api_uses_drfs_scoped_throttle(self, settings, monkeypatch):
        from rest_framework.test import APIRequestFactory
        from rest_framework.throttling import ScopedRateThrottle

        from tests.testapp.api import ArticleSearchAPI

        settings.SEARCH_THROTTLE = {"search": "1/min"}  # not DRF's: ignored
        monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"search": "2/min"})

        class Throttled(ArticleSearchAPI):
            throttle_classes = [ScopedRateThrottle]  # noqa: RUF012
            throttle_scope = "search"

        view = Throttled.as_view()
        factory = APIRequestFactory()
        codes = [view(factory.get("/api/search/?q=search")).status_code for _ in "abc"]
        assert codes == [200, 200, 429]

    def test_ipv6_clients_are_counted_by_their_network(self, settings):
        settings.SEARCH_THROTTLE = {"autocomplete": "1/min"}
        first = Client(REMOTE_ADDR="2001:db8:1:2::1")
        same_network = Client(REMOTE_ADDR="2001:db8:1:2::ffff")
        other = Client(REMOTE_ADDR="2001:db8:1:3::1")
        assert first.get("/autocomplete/?q=sea").status_code == 200
        assert same_network.get("/autocomplete/?q=sea").status_code == 429
        assert other.get("/autocomplete/?q=sea").status_code == 200

    def test_a_configured_client_function_tells_clients_apart(self, settings):
        settings.SEARCH_THROTTLE = {"autocomplete": "1/min"}
        settings.SEARCH_CLIENT = lambda request: request.headers.get("X-Real-IP", "")
        assert (
            Client(HTTP_X_REAL_IP="1.1.1.1").get("/autocomplete/?q=sea").status_code
            == 200
        )
        assert (
            Client(HTTP_X_REAL_IP="2.2.2.2").get("/autocomplete/?q=sea").status_code
            == 200
        )
        assert (
            Client(HTTP_X_REAL_IP="1.1.1.1").get("/autocomplete/?q=sea").status_code
            == 429
        )

    def test_clients_are_counted_apart(self, settings):
        settings.SEARCH_THROTTLE = {"autocomplete": "1/min"}
        first = Client(REMOTE_ADDR="10.0.0.1")
        second = Client(REMOTE_ADDR="10.0.0.2")
        assert first.get("/autocomplete/?q=sea").status_code == 200
        assert first.get("/autocomplete/?q=sea").status_code == 429
        assert second.get("/autocomplete/?q=sea").status_code == 200

    @pytest.mark.django_db(transaction=True)
    def test_async_views_count_without_blocking_the_event_loop(
        self, settings, monkeypatch
    ):
        import asyncio

        from django.core.cache.backends.locmem import LocMemCache
        from django.test import AsyncClient

        original = LocMemCache.add

        def add(self, *args, **kwargs):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return original(self, *args, **kwargs)
            raise AssertionError("a blocking cache call on the event loop")

        monkeypatch.setattr(LocMemCache, "add", add)
        settings.SEARCH_THROTTLE = {"search": "1/min"}

        async def get():
            client = AsyncClient()
            first = await client.get("/async/search.json?q=search")
            second = await client.get("/async/search.json?q=search")
            return first.status_code, second.status_code

        assert asyncio.run(get()) == (200, 429)


class TestCsrf:
    """Search views take click beacons without a CSRF token; nothing else."""

    def view(self, base):
        from django.http import HttpResponse

        class Contact(base):
            def post(self, request, *args, **kwargs):
                if "sift_click" in request.POST:
                    return super().post(request, *args, **kwargs)
                return HttpResponse("sent")

        return Contact.as_view()

    def test_a_views_own_post_needs_a_token(self):
        from django.test import RequestFactory

        from tests.testapp import views

        request = RequestFactory().post("/search/?q=search", {"message": "hi"})
        assert self.view(views.ArticleSearchView)(request).status_code == 403

    def test_a_beacon_needs_no_token(self):
        from django.test import RequestFactory

        from tests.testapp import views

        request = RequestFactory().post("/search/?q=search", {"sift_click": "1"})
        assert self.view(views.ArticleSearchView)(request).status_code == 204

    def test_a_post_without_a_handler_is_still_refused(self):
        client = Client(enforce_csrf_checks=True)
        assert client.post("/search/?q=search", {"message": "hi"}).status_code == 403


class TestSandboxPermission:
    URL = "/admin/django_sift/searchindex/testapp.article/search/?q=secret"

    def staff(self, *codenames):
        user = User.objects.create_user("+".join(codenames) or "none", is_staff=True)
        user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
        client = Client()
        client.force_login(user)
        return client

    def test_viewing_indexes_doesnt_show_documents(self):
        body = self.staff("view_indexjob").get(self.URL).content.decode()
        assert "Secret search plans" not in body
        assert "Can try searches in the admin" in body, "says what's missing"

    def test_the_preview_needs_its_own_permission(self):
        body = (
            self.staff("view_indexjob", "use_search_preview")
            .get(self.URL)
            .content.decode()
        )
        assert "Secret search plans" in body
