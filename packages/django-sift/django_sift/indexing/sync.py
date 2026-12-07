"""Writing recorded changes to the search backends, whichever way they were
recorded (on commit, inline, batched or from the outbox)."""

from itertools import batched

from django.db import DEFAULT_DB_ALIAS

from django_sift.indexes import ModelIndex
from django_sift.indexing.settings import BATCH_SIZE, Changes
from python_sift.backends.base.handler import backends
from python_sift.registry import registry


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
                backend.ensure_setup(stored)
                if documents:
                    backend.upsert(stored, documents)
                if gone:
                    backend.delete(stored, gone)
