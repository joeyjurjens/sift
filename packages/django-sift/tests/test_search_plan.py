"""The search preview's plan: how the search it showed ran, from that one
run, for those who may see every field."""

from django.contrib.auth.models import Permission, User
from django.template.loader import render_to_string
from django.test import Client

import pytest

from django_sift.configuration import rewrites
from django_sift.console.previews.plan import PlanRow, RunPlan
from django_sift.models import StopwordList, SynonymRule
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.backends.memory import MemoryBackend
from python_sift.query import rewrite
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

SEARCH = "/admin/django_sift/searchindex/testapp.article/search/"
SUMMARY = "For developers: how this search ran"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)
    yield
    rewrites.loader.invalidate()


def staff(*codenames: str) -> Client:
    user = User.objects.create_user("viewer", is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def viewer() -> Client:
    return staff("view_indexjob", "use_search_preview")


def rows(response) -> dict[str, PlanRow]:
    return {row.label: row for row in response.context["plan"].rows}


def test_the_plan_shows_what_rules_made_of_the_search(viewer):
    StopwordList.objects.create(index_name="testapp.article", words="the")
    SynonymRule.objects.create(index_name="testapp.article", rule="find => search")
    rewrites.loader.invalidate()
    response = viewer.get(SEARCH, {"q": "the find", "category": "dev"})
    assert [card.title for card in response.context["cards"]] == ["Django search"]
    found = rows(response)
    looks_for = found["Looks for"]
    assert "[w1 w2] in title^3" in looks_for.before[0]
    assert "w1" not in looks_for.after[0] and "w3" in looks_for.after[0]
    assert found["Filters"].after == ("category AnyOf",)
    assert not found["Filters"].changed
    assert found["Order"].after == ("score desc",)
    assert "Boosts" not in found, "nothing to say about it"
    plan = response.context["plan"]
    assert plan.alias == "default"
    assert Feature.TEXT_MATCH in plan.by_engine
    assert Feature.TEXT_SYNONYMS in plan.by_sift
    page = response.content.decode()
    shown = page[page.index(SUMMARY) :]
    assert "text.synonyms" in shown and "Memory scores Match queries" in shown


def test_the_plan_and_request_come_from_the_one_search_that_ran(viewer, monkeypatch):
    ran, rewritten, built = [], [], []
    execute = MemoryBackend.execute

    def counted(self, index, spec):
        ran.append(spec)
        return execute(self, index, spec)

    def rewriter(index, spec, backend):
        rewritten.append(spec)
        return spec

    def request(self, index, spec):
        built.append(spec)
        return {"built": True}

    monkeypatch.setattr(MemoryBackend, "execute", counted)
    monkeypatch.setattr(MemoryBackend, "request", request, raising=False)
    monkeypatch.setattr(rewrite, "rewriters", [*rewrite.rewriters, rewriter])
    response = viewer.get(SEARCH, {"q": "search", "sort": "-views"})
    assert response.context["cards"]
    assert len(ran) == len(rewritten) == 1
    assert built == ran
    assert rows(response)["Order"].after == ("views desc",)
    assert "does not use relevance" in response.content.decode()


def test_a_failed_search_has_no_plan(viewer, monkeypatch):
    def refuse(self, index, spec):
        raise ValueError("no such thing")

    monkeypatch.setattr(MemoryBackend, "execute", refuse)
    page = viewer.get(SEARCH, {"q": "search"}).content.decode()
    assert "no such thing" in page and SUMMARY not in page


def test_the_plan_needs_the_previews_permission():
    page = staff("view_indexjob").get(SEARCH, {"q": "search"}).content.decode()
    assert SUMMARY not in page and "title^3" not in page


def test_the_plan_is_escaped():
    odd = "<script>alert(1)</script>"
    plan = RunPlan(odd, odd, [PlanRow(odd, (odd,), (odd, odd))], (odd,))
    html = render_to_string("sift/console/search_plan.html", {"plan": plan})
    assert "<script" not in html
    assert html.count("&lt;script&gt;") == 7
