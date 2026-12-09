"""What the admin shows about an index: backend health and field roles."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext as _

from django_sift.configuration import drift
from django_sift.configuration.drift import Change
from django_sift.console import glossary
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
    """What went wrong reaching the engine, in plain words."""
    detail: str = ""
    """The engine's own error, for a developer."""
    missing: bool = False
    """The engine answers but has no index here yet: a rebuild makes it."""
    pending: list[Change] = field(default_factory=list)
    """Configuration changes a rebuild would apply to its documents."""
    pending_words: list[str] = field(default_factory=list)
    """The same changes as the console says them, by field label."""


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
        BackendStatus(
            alias,
            pending=pending[alias],
            pending_words=[describe(index, change) for change in pending[alias]],
        )
        for alias in index._meta.backends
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
        status.missing = _not_found(exc)
        status.error = str(
            glossary.STORAGE_MISSING if status.missing else glossary.STORAGE_ERROR
        )
        status.detail = f"{type(exc).__name__}: {exc}"
        return
    status.documents = sum(counts.values())
    if index._meta.partitions is not None:
        status.parts = counts


def _not_found(exc: Exception) -> bool:
    """Whether the engine answered that the index doesn't exist. Engines'
    clients raise their own errors, so this goes by status and wording."""
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if status == 404 or getattr(exc, "code", None) == 404:
        return True
    text = str(exc).lower()
    return any(
        words in text
        for words in ("index_not_found", "not found", "no such index", "not_found")
    )


def describe(index: type[Index], change: Change) -> str:
    """A change waiting for a rebuild, named by the field's label."""
    declared = index.get_fields().get(change.field)
    label = (
        declared.display_label
        if declared is not None
        else change.field.replace("_", " ").capitalize()
    )
    if change.kind == "added":
        return _("%(field)s: new field") % {"field": label}
    if change.kind == "removed":
        return _("%(field)s: no longer a field") % {"field": label}
    settings = ", ".join(
        str(glossary.STORED_SETTINGS.get(key, key)) for key in change.settings
    )
    return _("%(field)s: %(settings)s changed") % {
        "field": label,
        "settings": settings,
    }
