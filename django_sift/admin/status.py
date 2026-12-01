"""What the admin shows about an index: backend health and field roles."""

from dataclasses import dataclass, field
from typing import Any

from django_sift.core.backends.handler import backends
from django_sift.core.fields import ListField, TextField
from django_sift.core.index import Index


@dataclass
class BackendStatus:
    alias: str
    documents: int | None = None
    error: str = ""
    features: dict[str, Any] = field(default_factory=dict)


def backend_status(index: type[Index], alias: str) -> BackendStatus:
    status = BackendStatus(alias)
    try:
        backend = backends[alias]
        status.features = backend.features.as_dict()
        status.documents = index.search().using(alias).page(1, size=1).execute().total
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"
    return status


def field_rows(index: type[Index]) -> list[dict[str, Any]]:
    rows = []
    for name, declared in index.get_fields().items():
        element = declared.inner if isinstance(declared, ListField) else declared
        roles = [
            role
            for role in ("searchable", "filterable", "facetable", "sortable")
            if getattr(declared, role)
        ]
        rows.append(
            {
                "name": name,
                "type": element.type_name
                + ("[]" if isinstance(declared, ListField) else ""),
                "roles": roles,
                "null": declared.null,
                "boost": declared.boost if isinstance(declared, TextField) else None,
                "description": declared.description,
            }
        )
    return rows
