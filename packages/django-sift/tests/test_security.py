"""Protections that apply without each view having to remember them."""

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import Client

import pytest

from sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Public search notes", category="dev", views=10)
    Article.objects.create(title="Secret search plans", category="internal", views=10)
    indexing.update(ArticleIndex)


class TestRestrict:
    """One Index.restrict() override covers every request-driven search."""

    @pytest.fixture(autouse=True)
    def hide_internal(self, monkeypatch):
        def restrict(cls, search, request):
            if getattr(request, "user", None) and request.user.is_staff:
                return search
            return search.exclude(ArticleIndex.category == "internal")

        monkeypatch.setattr(ArticleIndex, "restrict", classmethod(restrict))

    @pytest.mark.parametrize(
        "url",
        [
            "/search/?q=search",
            "/search.json?q=search",
            "/autocomplete/?q=sea",
            "/async/autocomplete/?q=sea",
            "/api/search/?q=search",
            "/api/search/filtered/?q=search",
            "/api/articles/?q=search",
        ],
    )
    def test_every_entry_point_applies_it(self, url):
        body = Client().get(url).content.decode()
        assert "Public" in body
        assert "Secret" not in body

    def test_staff_see_everything(self):
        client = Client()
        client.force_login(User.objects.create_user("staff", is_staff=True))
        assert "Secret" in client.get("/search.json?q=search").content.decode()

    def test_search_params_apply_it_with_a_request(self):
        import sift

        class Params(sift.SearchParams):
            q = sift.params.Text()

            class Meta:
                index = ArticleIndex

        class Anonymous:
            user = None

        found = Params.parse({"q": "search"}).search(request=Anonymous()).execute()
        assert [hit.doc.title for hit in found] == ["Public search notes"]


class TestThrottling:
    @pytest.fixture(autouse=True)
    def clear(self):
        cache.clear()

    def test_off_until_configured(self):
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
            ("/api/search/?q=search", "search"),
        ],
    )
    def test_over_the_limit_is_429(self, settings, url, scope):
        settings.SEARCH_THROTTLE = {scope: "3/min"}
        client = Client()
        codes = [client.get(url).status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        assert int(client.get(url)["Retry-After"]) >= 1

    def test_clients_are_counted_apart(self, settings):
        settings.SEARCH_THROTTLE = {"autocomplete": "1/min"}
        first = Client(REMOTE_ADDR="10.0.0.1")
        second = Client(REMOTE_ADDR="10.0.0.2")
        assert first.get("/autocomplete/?q=sea").status_code == 200
        assert first.get("/autocomplete/?q=sea").status_code == 429
        assert second.get("/autocomplete/?q=sea").status_code == 200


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

    def test_the_sandbox_needs_its_own_permission(self):
        body = self.staff("view_indexjob", "use_sandbox").get(self.URL).content.decode()
        assert "Secret search plans" in body
