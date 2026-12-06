"""What the admin shows about an index: backend health and field roles."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sift.schema.index import Index


@dataclass
class BackendStatus:
    alias: str
    documents: int | None = None
    """None where not counted: only pages that show counts ask engines."""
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
    counts ask; ``applied`` is ``configuration.applied_signatures()`` for
    pages about many indexes."""
    from django_sift import configuration

    pending = configuration.pending_by_backend(index, applied)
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
        status.documents = sum(
            stored.search().using(status.alias).page(1, size=1).execute().total
            for stored in index.partitions()
        )
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"


def suggested_name(key: str) -> str:
    """A field name for an attribute key: lowercase, underscores."""
    import re

    name = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return name if name and name[0].isalpha() else f"attr_{name}"
