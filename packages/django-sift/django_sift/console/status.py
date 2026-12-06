"""What the admin shows about an index: backend health and field roles."""

from dataclasses import dataclass, field
from typing import Any

from sift.backends.base.handler import backends
from sift.schema.index import Index


@dataclass
class BackendStatus:
    alias: str
    documents: int | None = None
    error: str = ""
    features: dict[str, Any] = field(default_factory=dict)
    pending: list[str] = field(default_factory=list)
    """Configuration changes a rebuild would apply to its documents."""


def backend_status(index: type[Index], alias: str) -> BackendStatus:
    from django_sift import configuration

    status = BackendStatus(alias, pending=configuration.pending_changes(index, alias))
    try:
        backend = backends[alias]
        status.features = backend.features.as_dict()
        # Every partition's documents (sift.schema.partitions).
        status.documents = sum(
            stored.search().using(alias).page(1, size=1).execute().total
            for stored in index.partitions()
        )
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"
    return status


def suggested_name(key: str) -> str:
    """A field name for an attribute key: lowercase, underscores."""
    import re

    name = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return name if name and name[0].isalpha() else f"attr_{name}"
