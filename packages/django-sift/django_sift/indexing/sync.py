"""Writing recorded changes to the search backends, whichever way they were
recorded (on commit, inline, batched or from the outbox)."""

from itertools import batched

from django.db import DEFAULT_DB_ALIAS

from django_sift.indexes import ModelIndex
from django_sift.indexing.settings import BATCH_SIZE, Changes
from python_sift.backends.base.steps import run
from python_sift.indexing import _write
from python_sift.registry import registry


def sync(name: str, changes: Changes, *, using: str = DEFAULT_DB_ALIAS) -> None:
    """Upsert objects still in the index's queryset, read from database
    ``using``; remove the others.

    ``python_sift.indexing.refresh()`` does the same through
    ``load_objects()``; this reads by primary key from the database the
    change was written to instead, since a replica the router reads from may
    not have the change yet.
    """
    index = registry.get(name)
    assert issubclass(index, ModelIndex)
    for keys in batched(changes, BATCH_SIZE):
        present = list(index.get_queryset().using(using).filter(pk__in=keys))
        present_keys = {str(obj.pk) for obj in present}
        gone = [changes[key] for key in keys if key not in present_keys]
        run(_write(index, present, gone, tuple(index._meta.backends)))
