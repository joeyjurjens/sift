"""Django tasks: syncing tracked changes and running admin index jobs.

Uses ``django.tasks`` (Django 6.0+) or the ``django-tasks`` backport.
Importing this module raises ``ImportError`` when neither is installed;
callers fall back to running the work directly. Task arguments are plain
values so any task backend can serialize them.
"""

try:
    from django.tasks import task
except ImportError:  # Django < 6.0
    from django_tasks import task


@task
def flush_index_outbox(using: str = "default") -> None:
    """Sync database ``using``'s outbox (task mode's pending changes); see
    ``django_sift.indexing.outbox``."""
    from django_sift.indexing import outbox

    outbox.unschedule(using)
    outbox.flush(using=using)


@task
def run_index_job(job_id: int) -> None:
    from django_sift.indexing.jobs import run_job

    run_job(job_id)


@task
def prune_search_queries() -> None:
    """Remove recorded search queries older than the retention period; schedule daily."""
    from django_sift.analytics import prune

    prune()
