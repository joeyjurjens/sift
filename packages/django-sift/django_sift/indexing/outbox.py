"""The transactional outbox behind ``SEARCH_INDEXING = {"mode": "task"}``.

Changed objects are written to ``PendingChange`` in the same transaction as
the change, then a worker syncs them in batches with
``django_sift.indexing.flush_outbox()``. By default the worker is a Django
task (``flush_index_outbox``); ``SEARCH_INDEXING["schedule"]`` names a
function ``fn(using)`` to call on commit instead, e.g. one that queues a
Celery task, or is None to leave the outbox to ``manage.py sift flush``.
That makes task mode lossless and retryable:

- a rolled-back save leaves no row, a committed one survives restarts and
  search outages;
- a failed sync keeps its rows, counts the attempt and backs off
  exponentially (5 s, 10 s, 20 s ... up to an hour); the Django task
  re-schedules itself where the task backend can defer, otherwise the next
  flush retries;
- a row is only removed if it didn't change while being synced, so updates
  arriving mid-flush are never lost.

With a task backend that can defer (a real worker), flushes are deduplicated
per ``batch_window``, so a burst of saves becomes one flush. ``manage.py sift
flush`` drains the outbox too, e.g. from cron as a safety net.

Rows live in the database the change was written to, and are synced from it:
the task carries the alias.
"""

import datetime as dt
import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field
from functools import reduce
from operator import or_
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import F, Q, QuerySet
from django.utils import timezone
from django.utils.module_loading import import_string

from django_sift.coordination import coordination_cache
from django_sift.indexing.settings import BATCH_SIZE, Changes, batch_window, config
from django_sift.indexing.sync import sync
from django_sift.models import PendingChange

logger = logging.getLogger(__name__)

BACKOFF_SECONDS = 5
MAX_BACKOFF_SECONDS = 3600
SCHEDULED_KEY = "sift:outbox:scheduled:{using}"


def backoff(attempts: int) -> dt.timedelta:
    return dt.timedelta(
        seconds=min(BACKOFF_SECONDS * 2 ** max(attempts - 1, 0), MAX_BACKOFF_SECONDS)
    )


def record(name: str, changes: Changes, using: str) -> None:
    """Store changes in the outbox, inside the current transaction, and schedule a flush."""
    now = timezone.now()
    PendingChange.objects.using(using).bulk_create(
        [
            PendingChange(
                index_name=name, object_pk=pk, document_id=doc_id, changed_at=now
            )
            for pk, doc_id in changes.items()
        ],
        update_conflicts=True,
        unique_fields=["index_name", "object_pk"],
        update_fields=["document_id", "changed_at"],
    )
    transaction.on_commit(lambda: schedule(using=using), using=using, robust=True)


def require_worker() -> None:
    """Refuse task mode when nothing would flush the outbox."""
    if "schedule" in config():
        return
    try:
        from django_sift.indexing.tasks import flush_index_outbox  # noqa: F401 - checks the framework
    except ImportError as exc:
        raise ImproperlyConfigured(
            'SEARCH_INDEXING["mode"] = "task" needs Django 6.0+ or the '
            'django-tasks package, or a SEARCH_INDEXING["schedule"] function '
            "that starts your own worker (None to flush from cron)."
        ) from exc


def _task(config: dict[str, Any]) -> Any:
    from django_sift.indexing.tasks import flush_index_outbox

    options = {
        key: config[setting]
        for key, setting in (("backend", "task_backend"), ("queue_name", "queue_name"))
        if setting in config
    }
    return flush_index_outbox.using(**options) if options else flush_index_outbox


def schedule(*, using: str = DEFAULT_DB_ALIAS, at: dt.datetime | None = None) -> None:
    """Enqueue a flush of database ``using``'s outbox: deduplicated per
    window where the task backend can defer.

    With ``SEARCH_INDEXING["schedule"]`` its function is called instead,
    for new changes only: a retry waits for the next flush."""
    settings = config()
    if "schedule" in settings:
        if settings["schedule"] is not None and at is None:
            import_string(settings["schedule"])(using)
        return
    task = _task(settings)
    window = batch_window()
    if not task.get_backend().supports_defer:
        # Without deferral a retry can't wait; the next flush or `sift flush`
        # picks it up instead.
        if at is None:
            task.enqueue(using)
        return
    if at is None and window > 0:
        # One flush per window, however many commits happen in it. The
        # flush clears the key before reading rows, so commits after that
        # schedule the next one; the timeout only matters if it never runs
        # (whole seconds: Redis and memcached drop shorter ones).
        timeout = math.ceil(window)
        if not coordination_cache().add(
            SCHEDULED_KEY.format(using=using), True, timeout=timeout
        ):
            return
        at = timezone.now() + dt.timedelta(seconds=window)
    if at is None:
        task.enqueue(using)
    else:
        task.using(run_after=at).enqueue(using)


def unschedule(using: str = DEFAULT_DB_ALIAS) -> None:
    """Let the next commit schedule a flush: the one running now reads only
    the rows already there."""
    coordination_cache().delete(SCHEDULED_KEY.format(using=using))


@dataclass
class FlushReport:
    synced: int = 0
    failed: int = 0
    errors: dict[str, str] = field(default_factory=dict)


def flush(
    *,
    using: str = DEFAULT_DB_ALIAS,
    include_waiting: bool = False,
    limit: int | None = None,
) -> FlushReport:
    """Sync database ``using``'s due outbox rows, batch by batch, and
    schedule retries for failures.

    ``include_waiting`` also takes rows still backing off from a failure.

    Rows are read a page at a time, in (changed_at, id) order, each page
    after the last one read. Rows that change during the flush move past
    its start and are left to the flush their commit schedules.
    """
    pending = PendingChange.objects.using(using)
    report = FlushReport()
    started = timezone.now()
    after = Q()
    while limit is None or report.synced + report.failed < limit:
        now = timezone.now()
        due = pending.filter(after, changed_at__lte=started)
        if not include_waiting:
            due = due.filter(Q(retry_at__isnull=True) | Q(retry_at__lte=now))
        rows = list(due.order_by("changed_at", "id")[:BATCH_SIZE])
        if not rows:
            break
        last = rows[-1]
        after = Q(changed_at__gt=last.changed_at) | Q(
            changed_at=last.changed_at, id__gt=last.id
        )
        by_index: dict[str, list[PendingChange]] = defaultdict(list)
        for row in rows:
            by_index[row.index_name].append(row)
        for name, group in by_index.items():
            try:
                sync(
                    name,
                    {row.object_pk: row.document_id for row in group},
                    using=using,
                )
            except Exception as exc:
                logger.exception(
                    "Couldn't update search index %s from the outbox", name
                )
                _failed(pending, group, f"{type(exc).__name__}: {exc}", now)
                report.failed += len(group)
                report.errors[name] = f"{type(exc).__name__}: {exc}"
            else:
                # Only rows that didn't change since they were read.
                unchanged = reduce(
                    or_, (Q(id=row.id, changed_at=row.changed_at) for row in group)
                )
                pending.filter(unchanged).delete()
                report.synced += len(group)
    if report.failed:
        retry_at = pending.filter(retry_at__isnull=False).order_by("retry_at").first()
        if retry_at is not None and retry_at.retry_at is not None:
            try:
                schedule(using=using, at=retry_at.retry_at)
            except Exception:
                logger.exception("Couldn't schedule an outbox retry")
    return report


def _failed(
    pending: QuerySet[PendingChange],
    rows: list[PendingChange],
    error: str,
    now: dt.datetime,
) -> None:
    attempts = max(row.attempts for row in rows) + 1
    pending.filter(id__in=[row.id for row in rows]).update(
        attempts=F("attempts") + 1, last_error=error, retry_at=now + backoff(attempts)
    )
