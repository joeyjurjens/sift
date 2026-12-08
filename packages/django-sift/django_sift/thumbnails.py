"""Thumbnails: an image value, as a document stores it, as the address of
the image at a size.

What a document stores for an image depends on where the image lives: an
address, a file's name in Django's storage, a Wagtail image's id. An
adapter knows one of these. It says which index fields it handles, and
turns their values into addresses at a size, all values of a list at once
so a page of suggestions costs one query, not one per image.

django-sift has two adapters: stored files, for fields whose model field is
a ``FileField`` or ``ImageField`` (the file as stored, at its own size),
and addresses, for everything else (the value itself, when it's an
address). django-sift-wagtail adds Wagtail's images, which it resizes with
renditions. A project adds its own with ``add_adapter()``, e.g. for
easy-thumbnails or sorl-thumbnail; see the docs for both.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from django.core.exceptions import FieldDoesNotExist
from django.db import models

from python_sift.schema.fields import Field
from python_sift.schema.index import Index


@dataclass(frozen=True)
class Size:
    """The box a thumbnail fills, in CSS pixels. Adapters that resize crop
    to it; others give the image as it is, and the page scales it."""

    width: int
    height: int


class Thumbnails(Protocol):
    def handles(self, index: type[Index], field: Field[Any]) -> bool:
        """Whether ``field``'s values are images this adapter knows."""
        ...

    def urls(self, values: Collection[Any], size: Size) -> Mapping[str, str]:
        """The address of each value's image at ``size``, by the value as
        text. Values it can't find an image for are left out."""
        ...


def model_field(
    index: type[Index], field: Field[Any]
) -> "models.Field[Any, Any] | None":
    """The model field an index field reads, when the index is a
    ``ModelIndex`` and its source is a field of the model (``image`` or
    ``image_id``), not a path through relations or a method."""
    get_model = getattr(index, "get_model", None)
    if get_model is None:
        return None
    source = field.source or field.name
    if "." in source or "__" in source:
        return None
    meta = get_model()._meta
    try:
        return meta.get_field(source)
    except FieldDoesNotExist:
        pass
    for found in meta.concrete_fields:
        if found.attname == source:
            return found
    return None


class Addresses:
    """Values that are addresses already: ``https://…`` or ``/media/…``. The
    image is used as it is, whatever the size."""

    def handles(self, index: type[Index], field: Field[Any]) -> bool:
        return True

    def urls(self, values: Collection[Any], size: Size) -> dict[str, str]:
        return {
            str(value): str(value)
            for value in values
            if isinstance(value, str) and value.startswith(("http://", "https://", "/"))
        }


class StoredFiles:
    """Files a model's ``FileField`` or ``ImageField`` stored: the value is
    the file's name in Django's default storage, given as its address."""

    def handles(self, index: type[Index], field: Field[Any]) -> bool:
        return isinstance(model_field(index, field), models.FileField)

    def urls(self, values: Collection[Any], size: Size) -> dict[str, str]:
        from django.core.files.storage import default_storage

        return {
            str(value): default_storage.url(str(value)) for value in values if value
        }


_adapters: list[Thumbnails] = [StoredFiles()]
_fallback = Addresses()


def add_adapter(adapter: Thumbnails) -> None:
    """Use ``adapter`` for the fields it handles, before the ones added
    earlier. Call it from an ``AppConfig.ready()``."""
    if adapter not in _adapters:
        _adapters.insert(0, adapter)


def adapter_for(index: type[Index], field: Field[Any]) -> Thumbnails:
    """The adapter that makes ``field``'s thumbnails: the first that handles
    it, else values used as addresses."""
    return next(
        (adapter for adapter in _adapters if adapter.handles(index, field)), _fallback
    )


def thumbnail_urls(
    index: type[Index], field: Field[Any], values: Collection[Any], size: Size
) -> Mapping[str, str]:
    """The addresses of ``values``' images at ``size``, by the value as text."""
    wanted = list(
        dict.fromkeys(
            value for value in values if isinstance(value, str | int) and value != ""
        )
    )
    if not wanted:
        return {}
    return adapter_for(index, field).urls(wanted, size)
