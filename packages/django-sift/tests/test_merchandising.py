"""Merchandising: curations listed, edited with documents found by searching,
and previewed before saving."""

import datetime as dt

from django.contrib.auth.models import Permission, User
from django.test import Client
from django.utils import timezone

import pytest

from django_sift.models import Curation
from sift import indexing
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
    assert "already a curation for “search”" in again.content.decode()
    empty = admin_client.post(BASE + "new/", form(query="garden"))
    assert "Pin or hide at least one document" in empty.content.decode()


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
