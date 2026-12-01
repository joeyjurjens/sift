"""Keep model indexes in sync with model saves and deletes.

Signals only record *which* objects changed. A flush then re-reads them
through each index's ``get_queryset()``: objects still in it are upserted,
the rest are removed. Because the outcome depends only on the database at
flush time, it is correct even when a transaction rolls back (its stale
entries just re-sync the current state) or an object leaves an index's
queryset (e.g. it was unpublished).

Configured with ``SEARCH_INDEXING = {"mode": ...}``:

- ``"on_commit"`` (default): flush after the transaction commits, batching
  every change made in it.
- ``"inline"``: flush during the signal, before the transaction commits.
- ``"off"``: don't track; index with ``manage.py sift update`` or
  ``django_sift.core.indexing`` yourself.

``QuerySet.update()``, ``bulk_create()`` and raw SQL send no signals, so
re-index those objects explicitly, e.g. ``indexing.update(Index, queryset)``.
"""

import logging
from collections import defaultdict
from enum import StrEnum
from itertools import batched
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models, transaction
from django.db.models.signals import post_delete, post_save

from asgiref.local import Local

from .core.backends.handler import backends
from .core.registry import registry
from .indexes import ModelIndex

logger = logging.getLogger(__name__)

BATCH_SIZE = 500

type Pending = dict[str, dict[Any, str]]
"""Per index name: primary key -> document id, captured when the change happened."""


class IndexingMode(StrEnum):
    ON_COMMIT = "on_commit"
    INLINE = "inline"
    OFF = "off"


def indexing_mode() -> IndexingMode:
    config = getattr(settings, "SEARCH_INDEXING", {})
    value = config.get("mode", IndexingMode.ON_COMMIT)
    try:
        return IndexingMode(value)
    except ValueError:
        choices = ", ".join(mode.value for mode in IndexingMode)
        raise ImproperlyConfigured(
            f"SEARCH_INDEXING['mode'] is {value!r}; choose one of {choices}."
        ) from None


def indexes_for(model: type[models.Model]) -> list[type[ModelIndex]]:
    """Registered model indexes fed by ``model``, including via inheritance."""
    concrete = model._meta.concrete_model or model
    return [
        index
        for index in registry
        if issubclass(index, ModelIndex) and issubclass(concrete, index.get_model())
    ]


_state = Local()


def _pending(using: str) -> Pending:
    by_alias: dict[str, Pending] = getattr(_state, "pending", None) or {}
    _state.pending = by_alias
    return by_alias.setdefault(using, defaultdict(dict))


def record(instance: models.Model, using: str) -> None:
    """Note that ``instance`` changed, and schedule a flush per the indexing mode."""
    mode = indexing_mode()
    if mode is IndexingMode.OFF:
        return
    indexes = indexes_for(type(instance))
    if not indexes:
        return
    pending = _pending(using)
    for index in indexes:
        pending[index._meta.name][instance.pk] = index.get_document_id(instance)
    if mode is IndexingMode.INLINE:
        flush(using)
    else:
        # Every change adds a callback; the first one flushes them all.
        transaction.on_commit(lambda: flush(using), using=using, robust=True)


def flush(using: str) -> None:
    """Sync every recorded change for database ``using`` to the search backends."""
    by_alias: dict[str, Pending] = getattr(_state, "pending", None) or {}
    pending = by_alias.pop(using, None)
    for name, changes in (pending or {}).items():
        index = registry.get(name)
        assert issubclass(index, ModelIndex)
        try:
            sync(index, changes)
        except Exception:
            # A search outage must not break the write that triggered it.
            logger.exception("Couldn't update search index %s", name)


def sync(index: type[ModelIndex], changes: dict[Any, str]) -> None:
    """Upsert objects still in the index's queryset; remove the others."""
    for keys in batched(changes, BATCH_SIZE):
        present = list(index.get_queryset().filter(pk__in=keys))
        present_keys = {obj.pk for obj in present}
        gone = [changes[key] for key in keys if key not in present_keys]
        documents = [index.prepare(obj) for obj in present]
        for alias in index._meta.backends:
            backend = backends[alias]
            if documents:
                backend.upsert(index, documents)
            if gone:
                backend.delete(index, gone)


def _on_save(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    if not kwargs.get("raw"):
        record(instance, using)


def _on_delete(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    record(instance, using)


def connect() -> None:
    post_save.connect(_on_save, dispatch_uid="django_sift.tracking.save")
    post_delete.connect(_on_delete, dispatch_uid="django_sift.tracking.delete")
