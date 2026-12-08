import datetime as dt
import sys
from io import StringIO

from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import transaction
from django.test import Client
from django.utils import timezone

import pytest

pytest.importorskip("django.tasks")

from django_sift import indexing  # noqa: E402
from django_sift.indexing import outbox  # noqa: E402
from django_sift.models import PendingChange  # noqa: E402
from tests.testapp.models import Article  # noqa: E402
from tests.testapp.sift import ArticleIndex  # noqa: E402

pytestmark = pytest.mark.django_db

IMMEDIATE = {"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}}
DEFERRING = {"default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}}
BROKEN = {"default": {"BACKEND": "nowhere.Backend"}}
MEMORY = {"default": {"BACKEND": "python_sift.backends.memory.MemoryBackend"}}


@pytest.fixture(autouse=True)
def task_mode(settings):
    settings.SEARCH_INDEXING = {"mode": "task"}
    settings.TASKS = IMMEDIATE


def titles() -> list[str]:
    return sorted(hit.doc.title for hit in ArticleIndex.search().execute())


def test_changes_go_through_the_outbox_and_are_synced(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
        assert PendingChange.objects.count() == 1  # written in the same transaction
    assert titles() == ["Alpha"]
    assert not PendingChange.objects.exists()


def test_rolled_back_changes_leave_nothing(django_capture_on_commit_callbacks):
    with pytest.raises(RuntimeError), transaction.atomic():
        Article.objects.create(title="Alpha", category="dev")
        raise RuntimeError
    assert not PendingChange.objects.exists()


def test_failures_are_kept_and_retried(settings, django_capture_on_commit_callbacks):
    settings.SEARCH_BACKENDS = BROKEN
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    change = PendingChange.objects.get()
    assert change.attempts == 1 and "InvalidBackend" in change.last_error
    assert change.retry_at is not None and change.retry_at > timezone.now()

    assert outbox.flush().synced == 0  # still backing off
    settings.SEARCH_BACKENDS = MEMORY
    report = outbox.flush(include_waiting=True)
    assert (report.synced, report.failed) == (1, 0)
    assert titles() == ["Alpha"] and not PendingChange.objects.exists()


def test_backoff_grows_and_is_capped():
    assert outbox.backoff(1) == dt.timedelta(seconds=5)
    assert outbox.backoff(3) == dt.timedelta(seconds=20)
    assert outbox.backoff(30) == dt.timedelta(hours=1)


def test_changes_during_a_flush_are_not_lost(settings, monkeypatch):
    settings.TASKS = DEFERRING  # nothing runs on commit; we flush by hand
    article = Article.objects.create(title="Alpha", category="dev")
    original = outbox.sync

    def sync_while_it_changes(name, changes, *, using):
        original(name, changes, using=using)
        PendingChange.objects.update(
            changed_at=timezone.now() + dt.timedelta(seconds=1)
        )

    monkeypatch.setattr(outbox, "sync", sync_while_it_changes)
    assert outbox.flush().synced == 1
    assert PendingChange.objects.filter(object_pk=str(article.pk)).exists()


def test_bursts_schedule_one_deferred_flush(
    settings, django_capture_on_commit_callbacks
):
    from django.tasks import task_backends
    from django.tasks.backends.dummy import DummyBackend

    settings.TASKS = DEFERRING
    settings.SEARCH_INDEXING = {"mode": "task", "batch_window": 2}
    for number in range(3):
        with django_capture_on_commit_callbacks(execute=True):
            Article.objects.create(title=f"Article {number}", category="dev")
    backend = task_backends["default"]
    assert isinstance(backend, DummyBackend)
    assert len(backend.results) == 1
    assert backend.results[0].task.run_after is not None
    assert PendingChange.objects.count() == 3


def test_sift_flush_syncs_pending_changes(settings):
    settings.TASKS = DEFERRING
    Article.objects.create(title="Alpha", category="dev")
    out = StringIO()
    call_command("sift", "flush", stdout=out)
    assert "Synced 1 pending changes, 0 failed." in out.getvalue()


def test_admin_shows_the_backlog_and_retries(
    settings, django_capture_on_commit_callbacks
):
    settings.SEARCH_BACKENDS = BROKEN
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    settings.SEARCH_BACKENDS = MEMORY
    overview = client.get("/admin/django_sift/searchindex/").content.decode()
    assert "1 changed item couldn't be saved" in overview
    change = PendingChange.objects.get()
    response = client.post(
        "/admin/django_sift/pendingchange/",
        {"action": "retry_now", "_selected_action": [change.pk]},
        follow=True,
    )
    assert "Synced 1 pending changes, 0 failed." in response.content.decode()
    assert titles() == ["Alpha"]


def test_a_running_flush_lets_the_next_commit_schedule_another(settings):
    from django.tasks import task_backends

    from django_sift.indexing.tasks import flush_index_outbox

    settings.TASKS = DEFERRING
    settings.SEARCH_INDEXING = {"mode": "task", "batch_window": 0.5}
    from django.tasks.backends.dummy import DummyBackend

    outbox.schedule(using="default")
    outbox.schedule(using="default")
    backend = task_backends["default"]
    assert isinstance(backend, DummyBackend)
    assert len(backend.results) == 1
    flush_index_outbox.call()
    outbox.schedule(using="default")
    assert len(backend.results) == 2


@pytest.mark.django_db(databases=["default", "other"])
def test_the_outbox_is_flushed_from_the_database_it_was_written_to(
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True, using="other"):
        Article.objects.using("other").create(title="Alpha", category="dev")
    assert titles() == ["Alpha"]
    assert not PendingChange.objects.using("other").exists()


def test_jobs_are_enqueued_once_their_row_is_committed(
    django_capture_on_commit_callbacks,
):
    from django_sift.indexing.jobs import start_job
    from django_sift.models import IndexJob

    with django_capture_on_commit_callbacks() as callbacks:
        job = start_job(ArticleIndex, "default", IndexJob.Action.UPDATE)
        assert job.status == IndexJob.Status.PENDING
    assert len(callbacks) == 1
    callbacks[0]()
    job.refresh_from_db()
    assert job.status == IndexJob.Status.SUCCEEDED


scheduled: list[str] = []


def schedule_flush(using: str) -> None:
    """A SEARCH_INDEXING["schedule"] function, as a Celery task's caller would be."""
    scheduled.append(using)


def test_a_schedule_function_is_called_on_commit_instead_of_a_django_task(
    settings, django_capture_on_commit_callbacks
):
    from django.tasks import task_backends
    from django.tasks.backends.dummy import DummyBackend

    settings.TASKS = DEFERRING
    settings.SEARCH_INDEXING = {
        "mode": "task",
        "schedule": f"{__name__}.schedule_flush",
    }
    scheduled.clear()
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    assert scheduled == ["default"]
    backend = task_backends["default"]
    assert isinstance(backend, DummyBackend)
    assert not backend.results
    assert titles() == []

    report = indexing.flush_outbox(using="default")  # what the worker runs
    assert report.synced == 1
    assert titles() == ["Alpha"]


def test_a_schedule_of_none_leaves_the_outbox_to_sift_flush(
    settings, django_capture_on_commit_callbacks
):
    from django.tasks import task_backends
    from django.tasks.backends.dummy import DummyBackend

    settings.TASKS = DEFERRING
    settings.SEARCH_INDEXING = {"mode": "task", "schedule": None}
    with django_capture_on_commit_callbacks(execute=True):
        Article.objects.create(title="Alpha", category="dev")
    backend = task_backends["default"]
    assert isinstance(backend, DummyBackend)
    assert not backend.results
    assert PendingChange.objects.count() == 1
    call_command("sift", "flush", stdout=StringIO())
    assert titles() == ["Alpha"]


def test_task_mode_needs_django_tasks_only_without_a_schedule(settings, monkeypatch):
    monkeypatch.setitem(sys.modules, "django_sift.indexing.tasks", None)
    settings.SEARCH_INDEXING = {"mode": "task", "schedule": None}
    Article.objects.create(title="Alpha", category="dev")
    assert PendingChange.objects.count() == 1
    settings.SEARCH_INDEXING = {"mode": "task"}
    with pytest.raises(ImproperlyConfigured, match='"schedule"'):
        Article.objects.create(title="Beta", category="dev")


def test_a_large_backlog_is_flushed_page_by_page(settings):
    settings.TASKS = DEFERRING
    now = timezone.now()
    PendingChange.objects.bulk_create(
        PendingChange(
            index_name=ArticleIndex._meta.name,
            object_pk=str(number),
            document_id=str(number),
            changed_at=now,
        )
        for number in range(40_000)
    )
    report = outbox.flush()
    assert (report.synced, report.failed) == (40_000, 0)
    assert not PendingChange.objects.exists()


def test_a_flush_leaves_rows_changed_after_it_started_to_the_next_one(
    settings, monkeypatch
):
    settings.TASKS = DEFERRING
    Article.objects.create(title="Alpha", category="dev")
    original = outbox.sync
    calls = []

    def sync_while_it_keeps_changing(name, changes, *, using):
        calls.append(changes)
        original(name, changes, using=using)
        PendingChange.objects.update(
            changed_at=timezone.now() + dt.timedelta(seconds=1)
        )

    monkeypatch.setattr(outbox, "sync", sync_while_it_keeps_changing)
    assert outbox.flush().synced == 1
    assert len(calls) == 1
    assert PendingChange.objects.count() == 1


def test_paused_changes_never_reach_the_outbox(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        with indexing.paused():
            Article.objects.create(title="Alpha", category="dev")
            assert not PendingChange.objects.exists()
    assert titles() == []
    assert not PendingChange.objects.exists()
