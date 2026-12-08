"""Merchandising: curations listed, edited with documents found by searching,
and previewed before saving."""

import datetime as dt

from django.contrib.auth.models import Permission, User
from django.test import Client
from django.utils import timezone

import pytest

from django_sift.console import base
from django_sift.models import Curation
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

BASE = "/admin/django_sift/searchindex/testapp.article/merchandising/"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    for title in ("Django search", "Search engines", "Gardening"):
        Article.objects.create(title=title, category="dev", views=10)
    indexing.update(ArticleIndex)


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "admin@example.com", "x"))
    return client


def ids(name: str) -> list[str]:
    return [str(a.pk) for a in Article.objects.filter(title=name)]


def form(**values) -> dict[str, str]:
    return {
        "query": "search",
        "match_type": "exact",
        "enabled": "on",
        "pinned": "",
        "hidden": "",
        "active_from": "",
        "active_until": "",
        "note": "",
        "pk": "",
        **values,
    }


def test_the_list_says_what_each_curation_does_and_when(admin_client):
    now = timezone.now()
    Curation.objects.create(index_name="testapp.article", query="garden", pinned=["1"])
    Curation.objects.create(
        index_name="testapp.article",
        query="sale",
        hidden=["2"],
        active_from=now + dt.timedelta(days=3),
    )
    Curation.objects.create(
        index_name="testapp.article", query="old", pinned=["1"], enabled=False
    )
    page = admin_client.get(BASE).content.decode()
    assert "garden" in page and "1 pinned" in page and "Active" in page
    assert "Scheduled" in page and "1 hidden" in page and "Off" in page


def test_a_curation_is_made_from_ids_and_refuses_duplicates(admin_client):
    (gardening,) = ids("Gardening")
    (engines,) = ids("Search engines")
    response = admin_client.post(BASE + "new/", form(pinned=gardening, hidden=engines))
    saved = Curation.objects.get()
    assert response["Location"] == f"{BASE}{saved.pk}/"
    assert (saved.pinned, saved.hidden) == ([gardening], [engines])
    page = admin_client.get(f"{BASE}{saved.pk}/").content.decode()
    assert "Gardening" in page, "pinned documents show by title"
    again = admin_client.post(BASE + "new/", form(query="Search!", pinned=gardening))
    assert "There are pinned results for this already" in again.content.decode()
    empty = admin_client.post(BASE + "new/", form(query="garden"))
    assert "Pin or hide at least one item, or send" in empty.content.decode()


def test_the_preview_shows_unsaved_changes_in_place_of_the_saved_ones(admin_client):
    (gardening,) = ids("Gardening")
    (django,) = ids("Django search")
    saved = Curation.objects.create(
        index_name="testapp.article", query="search", hidden=[django]
    )
    page = admin_client.post(
        BASE + "preview/", form(pk=str(saved.pk), pinned=gardening)
    ).content.decode()
    # Gardening doesn't match "search", but a pin brings it to the top; the
    # draft no longer hides Django search.
    assert page.index("Gardening") < page.index("Search engines")
    assert "Django search" in page and "pinned" in page
    assert Curation.objects.get().hidden == [django], "a preview saves nothing"


def test_finding_documents_ignores_curations(admin_client):
    (django,) = ids("Django search")
    Curation.objects.create(
        index_name="testapp.article", query="django", hidden=[django]
    )
    found = admin_client.get(BASE + "find/", {"q": "django"}).content.decode()
    assert "Django search" in found and 'data-sift-add="pinned"' in found


def test_viewing_and_editing_need_their_permissions():
    user = User.objects.create_user("viewer", is_staff=True)
    user.user_permissions.set(
        Permission.objects.filter(codename__in=["view_indexjob", "view_curation"])
    )
    client = Client()
    client.force_login(user)
    assert client.get(BASE).status_code == 200
    assert "New curation" not in client.get(BASE).content.decode()
    assert client.post(BASE + "new/", form(pinned="1")).status_code == 403
    outsider = User.objects.create_user("outsider", is_staff=True)
    outsider.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client.force_login(outsider)
    assert client.get(BASE).status_code == 403


def curate(**values) -> Curation:
    from django_sift.configuration import rewrites

    row = Curation.objects.create(index_name="testapp.article", **values)
    rewrites.loader.invalidate()
    return row


def test_pins_lead_a_categorys_pages_without_search_text(client):
    Article.objects.create(title="Soup", category="food", views=1)
    indexing.update(ArticleIndex)
    gardening = ids("Gardening")[0]
    curate(query="", when_field="category", when_value="dev", pinned=[gardening])
    dev = ArticleIndex.search().filter(ArticleIndex.category == "dev").execute()
    assert [hit.id for hit in dev][0] == gardening and dev.total == 3
    food = ArticleIndex.search().filter(ArticleIndex.category == "food").execute()
    assert gardening not in [hit.id for hit in food], "only on dev's pages"
    ticked = client.get("/managed.json", {"category": "dev"}).json()
    assert ticked["hits"][0]["id"] == gardening, "a ticked value counts too"


def test_a_search_can_be_sent_to_a_page(client):
    curate(query="returns", redirect="/help/returns/")
    page = client.get("/managed/", {"q": "Returns"})
    assert page.status_code == 302 and page["Location"] == "/help/returns/"
    assert client.get("/managed.json", {"q": "returns"}).json() == {
        "redirect": "/help/returns/"
    }
    typing = client.get("/managed.json", {"q": "returns", "sift_typing": "1"})
    assert "hits" in typing.json(), "while typing, results show"
    filtered = client.get("/managed/", {"q": "returns", "category": "dev"})
    assert filtered.status_code == 200, "someone filtering wants results"


def test_a_redirect_doesnt_shadow_pins_for_the_same_search():
    curate(query="search", redirect="/elsewhere/")
    gardening = ids("Gardening")[0]
    curate(query="search", match_type="contains", pinned=[gardening])
    found = ArticleIndex.search("search").execute()
    assert [hit.id for hit in found][0] == gardening


def test_the_page_edits_where_a_curation_applies_and_redirects(admin_client):
    gardening = ids("Gardening")[0]
    data = form(query="", when_field="category", when_value="dev", pinned=gardening)
    preview = admin_client.post(BASE + "preview/", data).content.decode()
    assert "results without search text" in preview and "category: dev" in preview
    assert preview.index("Gardening") < preview.index("Django search")
    admin_client.post(BASE + "new/", data)
    saved = Curation.objects.get()
    assert (saved.query, saved.when_field, saved.when_value) == ("", "category", "dev")
    listing = admin_client.get(BASE).content.decode()
    assert "category: dev" in listing
    again = admin_client.post(BASE + "new/", data).content.decode()
    assert "There are pinned results for this already" in again
    redirect = form(query="returns", redirect="/help/returns/")
    shown = admin_client.post(BASE + "preview/", redirect).content.decode()
    assert "go to <code>/help/returns/</code>" in shown
    bad = admin_client.post(BASE + "new/", form(query="", redirect="/x/")).content
    assert "A redirect needs the search" in bad.decode()


@pytest.mark.django_db
def test_empty_lists_point_to_insights_only_when_analytics_is_installed(
    admin_client, monkeypatch
):

    relevance = "/admin/django_sift/searchindex/testapp.article/relevance/?tab=synonyms"
    assert "Insights" in admin_client.get(BASE).content.decode()
    assert "Insights lists" in admin_client.get(relevance).content.decode()
    installed = base.apps.is_installed
    monkeypatch.setattr(
        base.apps,
        "is_installed",
        lambda name: name != base.ANALYTICS and installed(name),
    )
    assert "from Insights" not in admin_client.get(BASE).content.decode()
    assert "Insights lists" not in admin_client.get(relevance).content.decode()
