"""Keeping indexes in step with the database: tracking model changes,
the outbox, batching bursts of writes, tasks and recorded index jobs.

Everything ``python_sift.indexing`` offers is here too (``update``,
``refresh``, ``rebuild``, ``delete``, ``clear``, ``setup`` and their async
twins), so ``sift.indexing.update()`` is the same call with ``import
python_sift as sift`` and ``import django_sift as sift``. ``paused()``
stops change tracking for a block, e.g. a bulk import.
"""

from typing import TYPE_CHECKING

from django.db import DEFAULT_DB_ALIAS

from django_sift.indexing.pausing import paused
from python_sift.indexing import *  # noqa: F403
from python_sift.indexing import __all__ as _core_all

if TYPE_CHECKING:
    from django_sift.indexing.outbox import FlushReport

__all__ = [*_core_all, "flush_outbox", "paused"]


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
