"""Recorded indexing runs (``IndexJob``), started from the admin or from code.

``start_job()`` records a job and runs it as a Django task when the tasks
framework is available (Django 6+, or the ``django-tasks`` backport), so a
configured worker runs it in the background, once the job's row is
committed; otherwise it runs right away.
"""

import logging
from typing import Any

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from django_sift.configuration import drift
from django_sift.models import IndexJob
from python_sift import indexing
from python_sift.registry import registry
from python_sift.schema.index import Index

logger = logging.getLogger(__name__)


def start_job(
    index: type[Index],
    backend: str,
    action: str,
    *,
    user: Any = None,
    partition: str = "",
) -> IndexJob:
    """Record and run a job; ``partition`` runs it on that one partition of
    a partitioned index (``python_sift.schema.partitions``) instead of all of them."""
    if partition:
        partitions = index._meta.partitions
        if partitions is None or partition not in partitions.all():
            raise ValueError(f"{index._meta.name} has no partition {partition!r}.")
    job = IndexJob.objects.create(
        index_name=index._meta.name,
        backend=backend,
        action=action,
        partition=partition,
        requested_by=user if getattr(user, "is_authenticated", False) else None,
    )
    try:
        from django_sift.indexing.tasks import run_index_job
    except ImportError:  # no tasks framework installed
        run_job(job.pk)
    else:
        # Once the row is committed, or a worker may look for it first.
        transaction.on_commit(lambda: run_index_job.enqueue(job.pk))
    job.refresh_from_db()
    return job


def runs_in_background() -> bool:
    """Whether ``start_job()`` hands jobs to a task worker. Without the
    tasks framework, or with its immediate backend (Django's default), a
    job runs in the request that starts it."""
    try:
        from django_sift.indexing.tasks import run_index_job
    except ImportError:
        return False
    return type(run_index_job.get_backend()).__name__ != "ImmediateBackend"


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
        # One partition's run leaves the others as they were: the index's
        # settings aren't applied everywhere until all are rebuilt.
        whole = not job.partition
        target = index.in_partition(job.partition) if job.partition else index
        match job.action:
            case IndexJob.Action.SETUP:
                indexing.setup(target, using=[job.backend])
                if whole:
                    drift.record_applied(index, job.backend, first_only=True)
            case IndexJob.Action.UPDATE:
                indexing.setup(target, using=[job.backend])
                indexing.update(target, using=[job.backend], progress=progress)
                if whole:
                    drift.record_applied(index, job.backend)
            case IndexJob.Action.REBUILD:
                indexing.rebuild(target, using=[job.backend], progress=progress)
                if whole:
                    drift.record_applied(index, job.backend)
            case IndexJob.Action.CLEAR:
                removed = sum(
                    result.wait().count or 0
                    for result in indexing.clear(target, using=[job.backend])
                )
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
