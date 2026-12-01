"""Recorded indexing runs (``IndexJob``), started from the admin or from code.

``start_job()`` records a job and runs it as a Django task when the tasks
framework is available (Django 6+, or the ``django-tasks`` backport), so a
configured worker runs it in the background; otherwise it runs right away.
"""

import logging
from typing import Any

from django.db.models import F
from django.utils import timezone

from django_sift.core import indexing
from django_sift.core.backends.handler import backends
from django_sift.core.index import Index
from django_sift.core.registry import registry
from django_sift.models import IndexJob

logger = logging.getLogger(__name__)


def start_job(
    index: type[Index], backend: str, action: str, *, user: Any = None
) -> IndexJob:
    job = IndexJob.objects.create(
        index_name=index._meta.name,
        backend=backend,
        action=action,
        requested_by=user if getattr(user, "is_authenticated", False) else None,
    )
    try:
        from django_sift.tasks import run_index_job
    except ImportError:  # no tasks framework installed
        run_job(job.pk)
    else:
        run_index_job.enqueue(job.pk)
    job.refresh_from_db()
    return job


def run_job(job_id: int) -> None:
    """Run a recorded job, keeping its status and document count up to date."""
    job = IndexJob.objects.get(pk=job_id)
    IndexJob.objects.filter(pk=job.pk).update(
        status=IndexJob.Status.RUNNING, started_at=timezone.now()
    )

    def progress(count: int) -> None:
        IndexJob.objects.filter(pk=job.pk).update(documents=F("documents") + count)

    try:
        index = registry.get(job.index_name)
        backend = backends[job.backend]
        match job.action:
            case IndexJob.Action.SETUP:
                backend.setup(index)
            case IndexJob.Action.UPDATE:
                indexing.update(index, using=[job.backend], progress=progress)
            case IndexJob.Action.REBUILD:
                indexing.rebuild(index, using=[job.backend], progress=progress)
            case IndexJob.Action.CLEAR:
                removed = backend.clear(index).wait().count
                IndexJob.objects.filter(pk=job.pk).update(documents=removed)
    except Exception as exc:
        logger.exception("Index job %s failed", job.pk)
        IndexJob.objects.filter(pk=job.pk).update(
            status=IndexJob.Status.FAILED,
            error=f"{type(exc).__name__}: {exc}",
            finished_at=timezone.now(),
        )
        return
    IndexJob.objects.filter(pk=job.pk).update(
        status=IndexJob.Status.SUCCEEDED, finished_at=timezone.now()
    )
