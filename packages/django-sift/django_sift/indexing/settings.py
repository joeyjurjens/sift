"""``SEARCH_INDEXING``, read in one place by tracking, the outbox and
batching (see ``django_sift.indexing.tracking`` for what each key does)."""

from enum import StrEnum
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

BATCH_SIZE = 500
"""Objects read back from the database, and outbox rows synced, at a time."""
DEFAULT_BATCH_WINDOW = 0.5

type Changes = dict[str, str]
"""Primary key (as text, so it can travel through a task queue) -> document id."""


class IndexingMode(StrEnum):
    ON_COMMIT = "on_commit"
    TASK = "task"
    INLINE = "inline"
    OFF = "off"


def config() -> dict[str, Any]:
    return getattr(settings, "SEARCH_INDEXING", {})


def indexing_mode() -> IndexingMode:
    value = config().get("mode", IndexingMode.ON_COMMIT)
    try:
        return IndexingMode(value)
    except ValueError:
        choices = ", ".join(mode.value for mode in IndexingMode)
        raise ImproperlyConfigured(
            f"SEARCH_INDEXING['mode'] is {value!r}; choose one of {choices}."
        ) from None


def batch_window() -> float:
    """Seconds bursts of changes are coalesced over; 0 writes each at once."""
    return float(config().get("batch_window", DEFAULT_BATCH_WINDOW))
