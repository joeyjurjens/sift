from django.contrib.auth.models import Permission, User
from django.test import Client

import pytest

from django_sift.models import IndexJob
from python_sift import indexing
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
    assert "Articles" in content and "testapp.article" in content
    assert "Kept in memory" in content
    assert "3 items" in content
    assert "Recorded searches" in content, "where the rest of search lives"


def test_the_home_page_reads_the_database_once_for_all_indexes(
    admin_client, monkeypatch
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    from django_sift.console import home
    from django_sift.models import PendingChange

    def copy(name: str) -> type[ArticleIndex]:
        # Not registered: the page is handed its indexes below.
        meta = type("Meta", (), {"name": name})
        return type(name.replace(".", "_"), (ArticleIndex,), {"Meta": meta})

    every = [ArticleIndex, copy("testapp.copy1"), copy("testapp.copy2")]
    for index in every:
        name = index._meta.name
        IndexJob.objects.create(index_name=name, backend="default", action="update")
        PendingChange.objects.create(
            index_name=name, object_pk="1", attempts=1, changed_at=timezone.now()
        )
    admin_client.get("/admin/django_sift/searchindex/")

    def queries(indexes):
        monkeypatch.setattr(home, "registry", indexes)
        with CaptureQueriesContext(connection) as captured:
            page = admin_client.get("/admin/django_sift/searchindex/")
        assert page.status_code == 200
        assert "1 changed item couldn't be saved" in page.content.decode()
        return len(captured)

    assert queries(every[:1]) == queries(every)


def test_only_pages_showing_document_counts_ask_the_engines(admin_client, monkeypatch):
    from django_sift.console import status

    counted = []
    monkeypatch.setattr(status, "_count", lambda index, found: counted.append(index))
    admin_client.get(DETAIL + "fields/")
    admin_client.get(SEARCH)
    assert not counted
    admin_client.get(DETAIL)
    assert counted == [ArticleIndex]


def test_the_home_page_shows_each_index_its_latest_job(admin_client):
    IndexJob.objects.create(
        index_name="testapp.article", backend="default", action="update"
    )
    IndexJob.objects.create(
        index_name="testapp.article", backend="default", action="clear"
    )
    content = admin_client.get("/admin/django_sift/searchindex/").content.decode()
    assert "Last: Remove all items" in content


def test_overview_shows_backends_their_health_and_actions(admin_client):
    content = admin_client.get(DETAIL).content.decode()
    assert "Up to date" in content and "memory" in content, "where it's stored"
    assert "Rebuild" in content and "Remove all items" in content
    assert "what the memory backend can do" in content and "Try a search" in content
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


def test_a_job_that_just_ran_says_just_now(admin_client):
    IndexJob.objects.create(
        index_name="testapp.article", backend="default", action="update"
    )
    home = admin_client.get("/admin/django_sift/searchindex/").content.decode()
    assert "Last: Refresh items, pending, just now" in home
    overview = admin_client.get(DETAIL).content.decode()
    assert "just now" in overview and "0 minutes" not in overview


def test_a_rebuild_asks_first_and_the_page_says_when_jobs_run_inline(
    admin_client, settings
):
    overview = admin_client.get(DETAIL).content.decode()
    assert 'data-confirm="Rebuild Articles? Every item is read' in overview
    assert "while the page loads" in overview, "no task worker: jobs run inline"
    assert "the assistant tools" not in overview
    try:
        import django.tasks  # noqa: F401
    except ImportError:  # Django < 6.0: the backport, where installed
        tasks = pytest.importorskip("django_tasks").__name__
    else:
        tasks = "django.tasks"
    # A backend that queues for a worker, as a real one would.
    settings.TASKS = {"default": {"BACKEND": f"{tasks}.backends.dummy.DummyBackend"}}
    queued = admin_client.get(DETAIL).content.decode()
    assert "while the page loads" not in queued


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


def test_a_pinned_result_says_pinned_instead_of_a_score(admin_client):
    from django_sift.models import Curation

    indexing.update(ArticleIndex)
    Curation.objects.create(index_name="testapp.article", query="search", pinned=["3"])
    page = admin_client.get(SEARCH, {"q": "search"})
    pinned, *others = page.context["cards"]
    assert pinned.id == "3" and pinned.pinned and pinned.score is None
    assert all(card.score is not None for card in others)
    assert "1000000000" not in page.content.decode()


def test_the_preview_pages_through_results(admin_client, monkeypatch):
    from django_sift.console import search_preview

    indexing.update(ArticleIndex)
    monkeypatch.setattr(search_preview, "PAGE_SIZE", 2)
    first = admin_client.get(SEARCH, {"sort": "-views"})
    assert [card.position for card in first.context["cards"]] == [1, 2]
    assert first.context["pager"]["previous"] == ""
    assert "sift_page=2" in first.context["pager"]["next"]
    assert "Page 1 of 2" in first.content.decode()
    second = admin_client.get(first.context["pager"]["next"])
    assert [(card.position, card.title) for card in second.context["cards"]] == [
        (3, "Gardening")
    ]
    assert "sift_page" not in second.context["pager"]["previous"], "page 1's address"
    assert second.context["pager"]["next"] == ""
    assert admin_client.get(SEARCH, {"sift_page": "x"}).status_code == 200


def test_unpinning_keeps_a_curation_that_holds_more(admin_client):
    from django_sift.models import Curation

    Curation.objects.create(
        index_name="testapp.article", query="search", pinned=["2"], note="Campaign"
    )
    curate = DETAIL + "preview/curate/"
    admin_client.post(curate, {"q": "search", "target": "unpin:2", "next": SEARCH})
    kept = Curation.objects.get()
    assert (kept.pinned, kept.note) == ([], "Campaign")


def test_pinning_into_a_curation_that_is_off_is_refused(admin_client):
    from django_sift.models import Curation

    Curation.objects.create(index_name="testapp.article", query="search", enabled=False)
    curate = DETAIL + "preview/curate/"
    response = admin_client.post(
        curate, {"q": "search", "target": "pin:2", "next": SEARCH}, follow=True
    )
    assert "are turned off" in response.content.decode()
    assert Curation.objects.get().pinned == []
    page = admin_client.get(SEARCH, {"q": "search"}).content.decode()
    assert "do nothing until they" in page


def test_curating_with_bad_input_is_a_bad_request(admin_client):
    curate = DETAIL + "preview/curate/"
    assert admin_client.post(curate, {"q": "", "target": "pin:2"}).status_code == 400
    assert admin_client.post(curate, {"q": "x", "target": "pin:"}).status_code == 400
    assert admin_client.post(curate, {"q": "x", "target": "boost:2"}).status_code == 400


def test_curating_needs_its_permissions():
    viewer = staff_client("viewer", "view_indexjob", "use_search_preview")
    response = viewer.post(DETAIL + "preview/curate/", {"q": "x", "target": "pin:1"})
    assert response.status_code == 403
    assert "Pin to top" not in viewer.get(SEARCH, {"q": "search"}).content.decode()


def test_viewing_and_running_jobs_need_their_permissions():
    outsider = staff_client("outsider")
    assert outsider.get("/admin/django_sift/searchindex/").status_code == 403
    viewer = staff_client("viewer", "view_indexjob")
    assert viewer.get(DETAIL).status_code == 200
    assert 'name="action"' not in viewer.get(DETAIL).content.decode()
    response = viewer.post(DETAIL + "run/", {"action": "rebuild", "backend": "default"})
    assert response.status_code == 403
    assert not IndexJob.objects.exists()


def test_every_feature_group_has_a_heading_in_the_overview():
    """A new feature group must not break the overview of backends that offer it."""
    from django_sift.console.overview import GROUPS
    from python_sift.backends.base.features import Feature

    groups = {feature.value.partition(".")[0] for feature in Feature}
    assert groups <= GROUPS.keys()
