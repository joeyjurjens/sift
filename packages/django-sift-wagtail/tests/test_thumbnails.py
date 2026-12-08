"""Wagtail's images as thumbnails: a field holding an image's id shows as a
rendition filling the size the suggestions ask for."""

import pytest
from wagtail.images.models import Image, Rendition
from wagtail.images.tests.utils import get_test_image_file

from django_sift import thumbnails
from django_sift.thumbnails import Size
from django_sift_wagtail.thumbnails import WagtailImages
from python_sift.schema.fields import IntegerField, KeywordField

pytestmark = pytest.mark.django_db


class RenditionIndex:
    """Stands in for a ModelIndex of a model with an image foreign key."""

    @staticmethod
    def get_model():
        return Rendition


def test_fields_reading_an_image_foreign_key_use_wagtails_images():
    image = IntegerField(source="image_id")
    image.name = "image"
    other = KeywordField(source="filter_spec")
    other.name = "spec"
    assert isinstance(thumbnails.adapter_for(RenditionIndex, image), WagtailImages)  # ty: ignore[invalid-argument-type]
    assert not isinstance(thumbnails.adapter_for(RenditionIndex, other), WagtailImages)  # ty: ignore[invalid-argument-type]


def test_an_images_thumbnail_is_a_rendition_filling_the_size(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    image = Image.objects.create(title="Kettle", file=get_test_image_file())
    found = WagtailImages().urls([image.pk, str(image.pk), 999_999], Size(48, 32))
    rendition = image.renditions.get()
    assert rendition.filter_spec == "fill-48x32"
    assert (rendition.width, rendition.height) == (48, 32)
    assert found == {str(image.pk): rendition.url}
