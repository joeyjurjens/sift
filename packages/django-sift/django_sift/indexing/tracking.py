"""Keep model indexes in sync with model changes.

Signals only record *which* indexed objects changed: the object itself, and
objects whose documents include data from it (``ModelIndex.Meta.related``).
A flush then re-reads them through each index's ``get_queryset()``: objects
still in it are upserted, the rest are removed. Because the outcome depends
only on the database at flush time, it is correct even when a transaction
rolls back (its stale entries just re-sync the current state) or an object
leaves an index's queryset (e.g. it was unpublished).

Configured with ``SEARCH_INDEXING``:

- ``{"mode": "on_commit"}`` (default): flush after the transaction commits,
  batching every change made in it.
- ``{"mode": "task"}``: changes go to an outbox table in the same
  transaction and a Django task (``django.tasks``, or the ``django-tasks``
  backport before Django 6.0) syncs them, retrying failures with backoff
  (see ``django_sift.indexing.outbox``). Optional ``"task_backend"`` and
  ``"queue_name"`` pick where it runs.
- ``{"mode": "inline"}``: flush during the signal, before the transaction
  commits.
- ``{"mode": "off"}``: don't track; index with ``manage.py sift update`` or
  ``sift.indexing`` yourself.

``"batch_window"`` (seconds, default 0.5; 0 turns it off) coalesces bursts:
an isolated change is written immediately, changes during the following
window are written together when it ends (see ``django_sift.indexing.batching``).
It applies to the ``on_commit`` and ``inline`` modes.

Changed objects are read back from the database they were written to, not
the router's read database: a replica may not have the change yet.

``QuerySet.update()``, ``bulk_create()`` and raw SQL send no signals, so
re-index those objects explicitly, e.g. ``indexing.update(Index, queryset)``.

Delete signals are connected only for the models indexes read (their own,
``Meta.related``'s and explicit ``through`` models), so deleting other models
stays a fast delete. Indexes registered after startup are followed too.
"""

import logging
from collections import defaultdict
from collections.abc import Iterable
from enum import StrEnum
from itertools import batched
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, models, transaction
from django.db.models.fields.reverse_related import ManyToManyRel
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete

from asgiref.local import Local

from django_sift.indexes import ModelIndex
from django_sift.indexing.batching import Throttle
from sift.backends.base.handler import backends
from sift.registry import registry
from sift.schema.index import Index

logger = logging.getLogger(__name__)

BATCH_SIZE = 500
DEFAULT_BATCH_WINDOW = 0.5

type Changes = dict[str, str]
"""Primary key (as text, so it can travel through a task queue) -> document id."""
type Pending = dict[str, Changes]
"""Changes per index name."""


class IndexingMode(StrEnum):
    ON_COMMIT = "on_commit"
    TASK = "task"
    INLINE = "inline"
    OFF = "off"


def _config() -> dict[str, Any]:
    return getattr(settings, "SEARCH_INDEXING", {})


def indexing_mode() -> IndexingMode:
    value = _config().get("mode", IndexingMode.ON_COMMIT)
    try:
        return IndexingMode(value)
    except ValueError:
        choices = ", ".join(mode.value for mode in IndexingMode)
        raise ImproperlyConfigured(
            f"SEARCH_INDEXING['mode'] is {value!r}; choose one of {choices}."
        ) from None


def _model_indexes() -> list[type[ModelIndex]]:
    return [index for index in registry if issubclass(index, ModelIndex)]


def indexes_for(model: type[models.Model]) -> list[type[ModelIndex]]:
    """Registered model indexes fed by ``model``, including via inheritance."""
    concrete = model._meta.concrete_model or model
    return [
        index for index in _model_indexes() if issubclass(concrete, index.get_model())
    ]


def dependents_of(instance: models.Model) -> Iterable[tuple[type[ModelIndex], Any]]:
    """(index, object) pairs whose documents include data from ``instance``."""
    for index in _model_indexes():
        for obj in index.get_related_objects(instance):
            yield index, obj


_state = Local()


def _pending(using: str) -> Pending:
    by_alias: dict[str, Pending] = getattr(_state, "pending", None) or {}
    _state.pending = by_alias
    return by_alias.setdefault(using, defaultdict(dict))


def record(instance: models.Model, using: str, *, itself: bool = True) -> None:
    """Note that ``instance`` (and what depends on it) changed, then schedule a flush.

    ``itself=False`` records only the dependents, for pre_delete: the object's
    own removal is recorded by post_delete.
    """
    mode = indexing_mode()
    if mode is IndexingMode.OFF:
        return
    affected = list(dependents_of(instance))
    if itself:
        affected += [(index, instance) for index in indexes_for(type(instance))]
    if not affected:
        return
    if mode is IndexingMode.TASK:
        _record_in_outbox(affected, using)
        return
    pending = _pending(using)
    for index, obj in affected:
        pending[index._meta.name][str(obj.pk)] = index.get_document_id(obj)
    if mode is IndexingMode.INLINE:
        flush(using)
    else:
        # Every change adds a callback; the first one flushes them all.
        transaction.on_commit(lambda: flush(using), using=using, robust=True)


def flush(using: str) -> None:
    """Sync every recorded change for database ``using`` to the search backends."""
    by_alias: dict[str, Pending] = getattr(_state, "pending", None) or {}
    pending = by_alias.pop(using, None) or {}
    throttle = _throttle()
    for name, changes in pending.items():
        try:
            if throttle is not None:
                throttle.submit((name, using), changes)
            else:
                sync(name, changes, using=using)
        except Exception:
            # A search outage must not break the write that triggered it.
            logger.exception("Couldn't update search index %s", name)


type ThrottleKey = tuple[str, str]
"""An index's name and the database its changes are read from."""

_throttles: dict[float, Throttle[ThrottleKey]] = {}


def _sync_batch(key: ThrottleKey, changes: Changes) -> None:
    name, using = key
    sync(name, changes, using=using)


def _throttle() -> Throttle[ThrottleKey] | None:
    """The process's throttle for SEARCH_INDEXING["batch_window"] (None when 0)."""
    window = float(_config().get("batch_window", DEFAULT_BATCH_WINDOW))
    if window <= 0:
        return None
    if window not in _throttles:
        _throttles[window] = Throttle(window, _sync_batch)
    return _throttles[window]


def drain() -> None:
    """Write every batch the throttle is still holding."""
    for throttle in list(_throttles.values()):
        throttle.drain()


def _record_in_outbox(affected: list[tuple[type[ModelIndex], Any]], using: str) -> None:
    try:
        from django_sift.indexing import outbox
        from django_sift.indexing.tasks import flush_index_outbox  # noqa: F401 - checks the framework
    except ImportError as exc:
        raise ImproperlyConfigured(
            'SEARCH_INDEXING["mode"] = "task" needs Django 6.0+ or the django-tasks package.'
        ) from exc
    by_index: dict[str, Changes] = defaultdict(dict)
    for index, obj in affected:
        by_index[index._meta.name][str(obj.pk)] = index.get_document_id(obj)
    for name, changes in by_index.items():
        outbox.record(name, changes, using)


def sync(name: str, changes: Changes, *, using: str = DEFAULT_DB_ALIAS) -> None:
    """Upsert objects still in the index's queryset, read from database
    ``using``; remove the others."""
    index = registry.get(name)
    assert issubclass(index, ModelIndex)
    for keys in batched(changes, BATCH_SIZE):
        present = list(index.get_queryset().using(using).filter(pk__in=keys))
        present_keys = {str(obj.pk) for obj in present}
        gone = [changes[key] for key in keys if key not in present_keys]
        # Each partition prepares its own documents (sift.schema.partitions).
        for stored in index.partitions():
            documents = stored.prepare_many(present, embed=False)
            for alias in index._meta.backends:
                backend = backends[alias]
                if documents:
                    backend.upsert(stored, documents)
                if gone:
                    backend.delete(stored, gone)


def _on_save(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    if not kwargs.get("raw"):
        record(instance, using)


def _on_pre_delete(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    # Before the delete, while cascades and SET_NULL haven't hidden the links.
    record(instance, using, itself=False)


def _on_delete(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    record(instance, using)


def _on_m2m_changed(
    sender: type[models.Model],
    instance: models.Model,
    action: str,
    reverse: bool,
    model: type[models.Model],
    pk_set: set[Any] | None,
    using: str,
    **kwargs: Any,
) -> None:
    if action == "pre_clear":
        # post_clear has no pk_set: note what's being cleared while it's there.
        cleared = _cleared()
        cleared[(sender, id(instance))] = list(
            _linked(sender, instance, reverse, model, using)
        )
        return
    if action not in ("post_add", "post_remove", "post_clear"):
        return
    record(instance, using)
    # The other side of the relation changed too, e.g. topic.articles.add().
    if action == "post_clear":
        others = _cleared().pop((sender, id(instance)), [])
    else:
        others = model._base_manager.using(using).filter(pk__in=pk_set or ())
    for other in others:
        record(other, using)


def _cleared() -> dict[tuple[type[models.Model], int], list[models.Model]]:
    cleared = getattr(_state, "cleared", None)
    if cleared is None:
        cleared = _state.cleared = {}
    return cleared


def _linked(
    through: type[models.Model],
    instance: models.Model,
    reverse: bool,
    model: type[models.Model],
    using: str,
) -> models.QuerySet[Any]:
    """``model``'s objects linked to ``instance`` through ``through``."""
    owner = model if reverse else type(instance)
    field = next(
        field
        for field in owner._meta.many_to_many
        if getattr(field.remote_field, "through", None) is through
    )
    lookup = field.name if reverse else field.related_query_name()
    return model._base_manager.using(using).filter(**{lookup: instance})


def _on_through_delete(
    sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any
) -> None:
    # Deleting a row of an explicit through model sends no m2m_changed: the
    # objects at both ends changed. Read afresh: an end may be gone too.
    for field in sender._meta.concrete_fields:
        target = field.related_model
        if isinstance(target, type) and issubclass(target, tuple(_tracked_models())):
            linked = target._base_manager.using(using).filter(
                pk=getattr(instance, field.attname)
            )
            for other in linked:
                record(other, using)


def _tracked_models() -> set[type[models.Model]]:
    """Models whose changes reach an index: indexed ones and ``Meta.related``'s."""
    tracked: set[type[models.Model]] = set()
    for index in _model_indexes():
        tracked.add(index.get_model())
        tracked.update(index.options().related)
    return tracked


def _subclasses(targets: set[type[models.Model]]) -> list[type[models.Model]]:
    """Installed models that are, or inherit from, ``targets``: deletes send
    signals with the deleted object's own class (a proxy, a child model)."""
    return [model for model in apps.get_models() if issubclass(model, tuple(targets))]


def connect() -> None:
    """Follow saves and many-to-many changes, and the deletes of every
    registered model index's models, including indexes registered later."""
    post_save.connect(_on_save, dispatch_uid="django_sift.indexing.tracking.save")
    m2m_changed.connect(
        _on_m2m_changed, dispatch_uid="django_sift.indexing.tracking.m2m"
    )
    registry.subscribe(_track_deletes)


def _track_deletes(index: type[Index]) -> None:
    """Connect delete signals for the models ``index`` reads. Per model: a
    delete receiver for every model would turn every QuerySet.delete() in
    the project into a slow, row-by-row delete."""
    if not issubclass(index, ModelIndex):
        return
    tracked = {index.get_model(), *index.options().related}
    for model in _subclasses(tracked):
        label = model._meta.label_lower
        pre_delete.connect(
            _on_pre_delete,
            sender=model,
            dispatch_uid=f"django_sift.indexing.tracking.pre_delete.{label}",
        )
        post_delete.connect(
            _on_delete,
            sender=model,
            dispatch_uid=f"django_sift.indexing.tracking.delete.{label}",
        )
    for through in _explicit_through_models(tracked):
        post_delete.connect(
            _on_through_delete,
            sender=through,
            dispatch_uid=f"django_sift.indexing.tracking.through.{through._meta.label_lower}",
        )


def _explicit_through_models(
    tracked: set[type[models.Model]],
) -> set[type[models.Model]]:
    """Through models the project declared for many-to-many relations of
    tracked models (auto-created ones are covered by m2m_changed)."""
    found: set[type[models.Model]] = set()
    for model in tracked:
        for field in model._meta.get_fields():
            if not field.many_to_many:
                continue
            relation = field if isinstance(field, ManyToManyRel) else field.remote_field
            through = getattr(relation, "through", None)
            if isinstance(through, type) and not through._meta.auto_created:
                found.add(through)
    return found
