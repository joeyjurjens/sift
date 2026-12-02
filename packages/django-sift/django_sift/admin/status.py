"""What the admin shows about an index: backend health and field roles."""

from dataclasses import dataclass, field
from typing import Any

from django.urls import reverse
from django.utils.http import urlencode

from sift.backends.handler import backends
from sift.fields import ListField, TextField
from sift.index import Index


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
        status.documents = index.search().using(alias).page(1, size=1).execute().total
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"
    return status


def field_rows(index: type[Index]) -> list[dict[str, Any]]:
    """Each effective field: what it's used for, and whether that comes from
    the code, an admin setting or an added field, with links to edit it."""
    from django_sift.models import AddedField, FieldSetting

    settings = {
        row.field_name: row
        for row in FieldSetting.objects.filter(index_name=index._meta.name)
    }
    added = {
        row.name: row for row in AddedField.objects.filter(index_name=index._meta.name)
    }
    rows = []
    for name, declared in index.get_fields().items():
        element = declared.inner if isinstance(declared, ListField) else declared
        roles = [
            role
            for role in ("searchable", "filterable", "facetable", "sortable")
            if getattr(declared, role)
        ]
        setting = settings.get(name)
        if declared.grouped_from:
            origin = "grouped"
            edit_url = ""  # edited with the field it groups
        elif name in added:
            origin = "added"
            edit_url = reverse(
                "admin:django_sift_addedfield_change", args=[added[name].pk]
            )
        elif setting is not None:
            origin = "configured"
            edit_url = reverse(
                "admin:django_sift_fieldsetting_change", args=[setting.pk]
            )
        else:
            origin = "code"
            edit_url = (
                reverse("admin:django_sift_fieldsetting_add")
                + "?"
                + urlencode({"index_name": index._meta.name, "field_name": name})
            )
        rows.append(
            {
                "name": name,
                "label": declared.label,
                "type": element.type_name
                + ("[]" if isinstance(declared, ListField) else ""),
                "roles": roles,
                "null": declared.null,
                "boost": element.boost if isinstance(element, TextField) else None,
                "language": getattr(element, "language", None),
                "description": declared.description,
                "origin": origin,
                "edit_url": edit_url,
                "configurable": declared.parent is None or name in added,
            }
        )
    return rows


def suggested_name(key: str) -> str:
    """A field name for an attribute key: lowercase, underscores."""
    import re

    name = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return name if name and name[0].isalpha() else f"attr_{name}"
