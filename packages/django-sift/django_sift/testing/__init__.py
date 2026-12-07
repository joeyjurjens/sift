"""Testing a Django project's searches.

sift keeps some state per process: backends (a memory backend keeps its
documents on the instance), the admin's rules and settings as last loaded,
batches of index writes waiting for their window, and cached results.
``reset_search()`` puts all of it back, so each test starts from the
settings alone. ``SearchTestMixin`` calls it around each test of a
``TestCase``; the ``reset_search`` pytest fixture does the same for pytest
(django-sift registers it with pytest, no ``pytest_plugins`` needed).

Everything ``python_sift.testing`` offers (the conformance suite and its
documents) is here too.
"""

import importlib
import unittest
from typing import TYPE_CHECKING, Any

__all__ = ["SearchTestMixin", "reset_search"]

# Type checkers see the TestCase the mixin is put before.
_TestCase = unittest.TestCase if TYPE_CHECKING else object


def reset_search() -> None:
    from django.core.cache import cache
    from django.db import connections

    from django_sift import configuration
    from django_sift.configuration import rewrites
    from django_sift.indexing import tracking
    from django_sift.indexing.outbox import SCHEDULED_KEY
    from python_sift.backends.base.handler import backends
    from python_sift.registry import registry

    tracking.discard()
    for alias, settings in backends.settings.items():
        if settings.get("CACHE"):
            for index in registry:
                backends[alias].invalidate(index)
    backends.close_all()
    configuration.loader.forget()
    rewrites.loader.forget()
    cache.delete_many(
        [
            configuration.VERSION_KEY,
            rewrites.VERSION_KEY,
            *(SCHEDULED_KEY.format(using=alias) for alias in connections),
        ]
    )


class SearchTestMixin(_TestCase):
    """Resets sift before and after each test; put it before ``TestCase``."""

    def setUp(self) -> None:
        reset_search()
        self.addCleanup(reset_search)
        super().setUp()


def __getattr__(name: str) -> Any:
    # python_sift.testing imports pytest: only when one of its names is used.
    core = importlib.import_module("python_sift.testing")
    try:
        return getattr(core, name)
    except AttributeError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
