"""Wagtail's images as thumbnails (``django_sift.thumbnails``): added when
the app loads, for index fields whose model field is a foreign key to the
image model. The document stores the image's id (``source="photo_id"``, or
``source="photo"`` read as its id), and a thumbnail is a rendition that
fills the size, made once and kept by Wagtail."""

from collections.abc import Collection
from typing import Any

from django.db import models

from wagtail.images import get_image_model

from django_sift.thumbnails import Size, model_field
from python_sift.schema.fields import Field
from python_sift.schema.index import Index


class WagtailImages:
    def handles(self, index: type[Index], field: Field[Any]) -> bool:
        found = model_field(index, field)
        return (
            isinstance(found, models.ForeignKey)
            and found.remote_field.model is get_image_model()
        )

    def urls(self, values: Collection[Any], size: Size) -> dict[str, str]:
        spec = f"fill-{size.width}x{size.height}"
        ids = {_id(value) for value in values} - {None}
        images = get_image_model().objects.filter(pk__in=ids).prefetch_renditions(spec)
        found = {str(image.pk): image.get_rendition(spec).url for image in images}
        return {
            str(value): found[key]
            for value in values
            if (key := str(_id(value))) in found
        }


def _id(value: Any) -> int | None:
    value = getattr(value, "pk", value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
