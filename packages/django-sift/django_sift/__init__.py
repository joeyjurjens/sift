from typing import TYPE_CHECKING, Any

from sift import *  # noqa: F403
from sift import __all__ as _core_all

if TYPE_CHECKING:
    from django_sift.indexes import ModelIndex
    from django_sift.orm import in_queryset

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
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
