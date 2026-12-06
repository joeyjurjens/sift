from django.db import models

from wagtail.models import TranslatableMixin


class Notice(TranslatableMixin, models.Model):
    """A Wagtail snippet translated the Wagtail way: an object per locale,
    sharing a ``translation_key``."""

    title = models.CharField(max_length=200)

    class Meta(TranslatableMixin.Meta):
        app_label = "wagtailapp"
