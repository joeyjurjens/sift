from typing import TYPE_CHECKING, Any

from .core import *  # noqa: F403
from .core import __all__ as _core_all

if TYPE_CHECKING:
    from .indexes import ModelIndex

__all__ = [*_core_all, "ModelIndex"]


def __getattr__(name: str) -> Any:
    # Django-dependent names load lazily so `django_sift.core` stays importable
    # without Django.
    if name == "ModelIndex":
        from .indexes import ModelIndex

        return ModelIndex
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
