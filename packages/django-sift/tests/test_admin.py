from dataclasses import replace

from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift.models import IndexJob
from sift import indexing
from sift.backends.features import Feature
from sift.backends.memory import MemoryBackend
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
    assert "testapp.Article" in content
    assert "3 documents" in content


def test_overview_shows_backends_their_health_and_actions(admin_client):
    content = admin_client.get(DETAIL).content.decode()
    assert "Up to date" in content and "Memory" in content, "each backend's engine"
    assert "Rebuild" in content and "Clear all documents" in content
    assert "What this engine can do" in content and "Try a search" in content
    assert admin_client.get("/admin/django_sift/searchindex/nope/").status_code == 404


def test_rebuild_job_runs_and_is_recorded(admin_client):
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


def test_failed_job_records_the_error(admin_client, settings):
    settings.SEARCH_BACKENDS = {"default": {"BACKEND": "nowhere.Backend"}}
    admin_client.post(DETAIL + "run/", {"action": "update", "backend": "default"})
    job = IndexJob.objects.get()
    assert job.status == "failed" and "InvalidBackend" in job.error


def test_sandbox_runs_searches_with_filters_facets_and_sort(admin_client):
    indexing.update(ArticleIndex)
    content = admin_client.get(
        SEARCH,
        {
            "sandbox": "1",
            "f-q": "search",
            "f-category": ["dev"],
            "filters": "views__gte=40",
            "f-sort": "-views",
        },
    ).content.decode()
    assert "2 matches in" in content
    assert content.index("Django search") < content.index("Search engines")
    assert "dev (2)" in content
    assert 'name="f-views_min"' in content
    assert "Raw response" in content


def test_sandbox_shows_bad_filters_instead_of_crashing(admin_client):
    content = admin_client.get(
        SEARCH, {"sandbox": "1", "filters": "views__gte=lots"}
    ).content.decode()
    assert "ValueError" in content


def test_permissions():
    outsider = staff_client("outsider")
    assert outsider.get("/admin/django_sift/searchindex/").status_code == 403
    viewer = staff_client("viewer", "view_indexjob")
    assert viewer.get(DETAIL).status_code == 200
    assert 'name="action"' not in viewer.get(DETAIL).content.decode()
    response = viewer.post(DETAIL + "run/", {"action": "rebuild", "backend": "default"})
    assert response.status_code == 403
    assert not IndexJob.objects.exists()


def test_sandbox_ignores_a_bad_size(admin_client):
    response = admin_client.get(SEARCH, {"sandbox": "1", "size": "lots"})
    assert response.status_code == 200


class AnalyzingBackend(MemoryBackend):
    features = replace(
        MemoryBackend.features,
        supported=MemoryBackend.features.supported | {Feature.ANALYZE},
    )

    def _analyze(self, index, field, text):
        return [word.lower() for word in text.split()]


def test_analyze_text_shows_tokens(admin_client, settings):
    import sift

    settings.SEARCH_BACKENDS = {"default": {"BACKEND": f"{__name__}.AnalyzingBackend"}}
    sift.search_backends.close_all()
    page = admin_client.get(
        SEARCH, {"analyze_field": "title", "analyze_text": "Big Houses"}
    )
    content = page.content.decode()
    assert "Analyze text" in content
    assert '<span class="sift-tag">big</span>' in content
