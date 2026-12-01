"""Django tasks: syncing tracked changes and running admin index jobs.

Uses ``django.tasks`` (Django 6.0+) or the ``django-tasks`` backport.
Importing this module raises ``ImportError`` when neither is installed;
callers fall back to running the work directly. Task arguments are plain
values so any task backend can serialize them.
"""

try:
    from django.tasks import task
except ImportError:  # Django < 6.0
    from django_tasks import task  # ty: ignore[import-not-found]


@task
def sync_index(name: str, changes: dict[str, str]) -> None:
    """Sync recorded changes (primary key -> document id) of index ``name``."""
    from django_sift.tracking import sync

    sync(name, changes)


@task
def run_index_job(job_id: int) -> None:
    from django_sift.jobs import run_job

    run_job(job_id)
