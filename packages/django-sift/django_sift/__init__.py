"""Everything in ``py_sift``, plus the Django pieces; ``import django_sift as sift``.

Through the alias, sift's modules work as they do on ``py_sift`` itself
(``sift.schema.translations``, ``sift.query.cursor``), except the names
django-sift has its own modules for: ``backends``, ``checks``,
``configuration`` and ``indexing`` are django-sift's. Import py_sift's with
``from py_sift import indexing``.
"""

import importlib
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from py_sift import *  # noqa: F403
from py_sift import __all__ as _core_all

if TYPE_CHECKING:
    from django_sift.indexes import ModelIndex
    from django_sift.orm import in_queryset

    # What __getattr__ forwards, for type checkers.
    from py_sift import display as display
    from py_sift import exceptions as exceptions
    from py_sift import query as query
    from py_sift import results as results
    from py_sift import schema as schema
    from py_sift import testing as testing
    from py_sift import text as text

__all__ = [*_core_all, "ModelIndex", "in_queryset"]


def __getattr__(name: str) -> Any:
    # Django-dependent names load lazily so `sift` stays importable
    # without Django.
    if name == "ModelIndex":
        from django_sift.indexes import ModelIndex

        return ModelIndex
    if name == "in_queryset":
        from django_sift.orm import in_queryset

        return in_queryset
    if name.isidentifier() and not name.startswith("_"):
        # A module of django-sift's own wins over sift's of the same name,
        # whether or not it has been imported yet.
        if find_spec(f"{__name__}.{name}") is not None:
            return importlib.import_module(f"{__name__}.{name}")
        if find_spec(f"py_sift.{name}") is not None:
            return importlib.import_module(f"py_sift.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
