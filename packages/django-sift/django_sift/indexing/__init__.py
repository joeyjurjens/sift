"""Keeping indexes in step with the database: tracking model changes,
the outbox, batching bursts of writes, tasks and recorded index jobs."""

from typing import TYPE_CHECKING

from django.db import DEFAULT_DB_ALIAS

if TYPE_CHECKING:
    from django_sift.indexing.outbox import FlushReport

__all__ = ["flush_outbox"]


def flush_outbox(
    *, using: str = DEFAULT_DB_ALIAS, include_waiting: bool = False
) -> "FlushReport":
    """Sync task mode's pending changes in database ``using``: what a worker
    runs when ``SEARCH_INDEXING["schedule"]`` calls it.

    ``include_waiting`` also retries changes still backing off from a
    failure.
    """
    from django_sift.indexing import outbox

    outbox.unschedule(using)
    return outbox.flush(using=using, include_waiting=include_waiting)
