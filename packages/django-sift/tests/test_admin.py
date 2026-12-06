from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift.models import IndexJob
from sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

DETAIL = "/admin/django_sift/searchindex/testapp.article/"
SEARCH = DETAIL + "search/"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(
        title="Django search", category="dev", tags="python", views=500
    )
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Gardening", category="home", views=10)


@pytest.fixture
def admin_client() -> Client:
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "admin@example.com", "x"))
    return client


def staff_client(username: str, *codenames: str) -> Client:
    user = User.objects.create_user(username, is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    client = Client()
    client.force_login(user)
    return client


def test_admin_index_lists_search_section(admin_client):
    content = admin_client.get("/admin/").content.decode()
    assert "Search indexes" in content
    assert "Index jobs" in content


def test_overview_shows_indexes_and_document_counts(admin_client):
    indexing.update(ArticleIndex)
    content = admin_client.get("/admin/django_sift/searchindex/").content.decode()
    assert "testapp.article" in content
    assert "from testapp.Article" in content
    assert "3 documents" in content
    assert "Recorded searches" in content, "where the rest of search lives"


def test_overview_shows_backends_their_health_and_actions(admin_client):
    content = admin_client.get(DETAIL).content.decode()
    assert "Up to date" in content and "Memory" in content, "each backend's engine"
    assert "Rebuild" in content and "Clear all documents" in content
    assert "What this engine can do" in content and "Try a search" in content
    assert admin_client.get("/admin/django_sift/searchindex/nope/").status_code == 404


def test_rebuild_job_runs_and_is_recorded(
    admin_client, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post(
            DETAIL + "run/", {"action": "rebuild", "backend": "default"}
        )
    assert response.status_code == 302
    job = IndexJob.objects.get()
    assert (job.action, job.status, job.documents) == ("rebuild", "succeeded", 3)
    assert job.requested_by is not None and job.duration is not None
    assert ArticleIndex.search().execute().total == 3
    follow = admin_client.get(DETAIL).content.decode()
    assert "Succeeded" in follow


def test_failed_job_records_the_error(
    admin_client, settings, django_capture_on_commit_callbacks
):
    settings.SEARCH_BACKENDS = {"default": {"BACKEND": "nowhere.Backend"}}
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(DETAIL + "run/", {"action": "update", "backend": "default"})
    job = IndexJob.objects.get()
    assert job.status == "failed" and "InvalidBackend" in job.error


def test_preview_searches_like_the_page(admin_client):
    indexing.update(ArticleIndex)
    content = admin_client.get(
        SEARCH, {"q": "search", "category": "dev", "sort": "-views"}
    ).content.decode()
    assert "2</strong> results" in content
    assert content.index("Django search") < content.index("Search engines")
    assert "dev (2)" in content and 'name="views_min"' in content
    code_form = admin_client.get(
        SEARCH, {"q": "search", "sift_form": "testapp.articles"}
    ).content.decode()
    assert "Development (" in code_form, "the code form's own labels"


def test_preview_shows_bad_input_instead_of_crashing(admin_client):
    response = admin_client.get(SEARCH, {"views_min": "lots"})
    assert response.status_code == 200
    assert "errorlist" in response.content.decode()


def test_pinning_and_hiding_from_the_preview(admin_client):
    from django_sift.models import Curation

    indexing.update(ArticleIndex)
    curate = DETAIL + "preview/curate/"
    admin_client.post(curate, {"q": "Search!", "target": "pin:2", "next": SEARCH})
    admin_client.post(curate, {"q": "search", "target": "hide:3", "next": SEARCH})
    curation = Curation.objects.get()
    assert (curation.query, curation.pinned, curation.hidden) == (
        "search",
        ["2"],
        ["3"],
    )
    content = admin_client.get(SEARCH, {"q": "search"}).content.decode()
    assert "Unpin" in content and "Hidden for “search”" in content
    admin_client.post(curate, {"q": "search", "target": "unpin:2", "next": SEARCH})
    admin_client.post(curate, {"q": "search", "target": "unhide:3", "next": SEARCH})
    assert not Curation.objects.exists(), "nothing left to curate"


def test_curating_needs_its_permissions():
    viewer = staff_client("viewer", "view_indexjob", "use_sandbox")
    response = viewer.post(DETAIL + "preview/curate/", {"q": "x", "target": "pin:1"})
    assert response.status_code == 403
    assert "Pin to top" not in viewer.get(SEARCH, {"q": "search"}).content.decode()


def test_permissions():
    outsider = staff_client("outsider")
    assert outsider.get("/admin/django_sift/searchindex/").status_code == 403
    viewer = staff_client("viewer", "view_indexjob")
    assert viewer.get(DETAIL).status_code == 200
    assert 'name="action"' not in viewer.get(DETAIL).content.decode()
    response = viewer.post(DETAIL + "run/", {"action": "rebuild", "backend": "default"})
    assert response.status_code == 403
    assert not IndexJob.objects.exists()
