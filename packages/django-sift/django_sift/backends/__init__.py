"""The backends: python-sift's (``python_sift.backends``), plus the SQL
backends that use Django's database connections (``postgres``, ``sqlite``).

Everything ``python_sift.backends`` offers is here too, so
``sift.backends.backends["default"]`` means the same with
``import python_sift as sift`` and ``import django_sift as sift``.
"""

import importlib
from importlib.util import find_spec
from types import ModuleType

from python_sift.backends import *  # noqa: F403
from python_sift.backends import __all__ as __all__


def __getattr__(name: str) -> ModuleType:
    # The engines python-sift ships (sift.backends.meilisearch, ...), and
    # this package's own postgres and sqlite before python-sift's, whether or
    # not they have been imported yet.
    if name.isidentifier() and not name.startswith("_"):
        for package in (__name__, "python_sift.backends"):
            if find_spec(f"{package}.{name}") is not None:
                return importlib.import_module(f"{package}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
