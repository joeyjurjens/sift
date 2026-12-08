"""What the admin shows about an index: backend health and field roles."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django_sift.configuration import drift
from python_sift.schema.index import Index


@dataclass
class BackendStatus:
    alias: str
    documents: int | None = None
    """None where not counted: only pages that show counts ask engines."""
    parts: dict[str, int] = field(default_factory=dict)
    """For an index stored in parts (``python_sift.schema.partitions``):
    each part's documents, by its value, where counted."""
    error: str = ""
    pending: list[str] = field(default_factory=list)
    """Configuration changes a rebuild would apply to its documents."""


def backend_statuses(
    index: type[Index],
    *,
    documents: bool = False,
    applied: Mapping[tuple[str, str], dict[str, Any]] | None = None,
) -> list[BackendStatus]:
    """The index's state on each of its backends. Counting ``documents``
    costs a request per backend and partition, so only pages showing
    counts ask; ``applied`` is ``drift.applied_signatures()`` for
    pages about many indexes."""
    pending = drift.pending_by_backend(index, applied)
    statuses = [
        BackendStatus(alias, pending=pending[alias]) for alias in index._meta.backends
    ]
    if documents:
        for status in statuses:
            _count(index, status)
    return statuses


def _count(index: type[Index], status: BackendStatus) -> None:
    try:
        # Every partition's documents (sift.schema.partitions).
        counts = {
            stored.partition or "": stored.search()
            .using(status.alias)
            .page(1, size=1)
            .execute()
            .total
            for stored in index.partitions()
        }
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"
        return
    status.documents = sum(counts.values())
    if index._meta.partitions is not None:
        status.parts = counts
