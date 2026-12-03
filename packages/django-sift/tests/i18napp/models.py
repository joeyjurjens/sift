from django.db import models

from parler.models import TranslatableModel, TranslatedFields


class Book(models.Model):
    """Translated by django-modeltranslation (``translation.py``)."""

    title = models.CharField(max_length=200)
    isbn = models.CharField(max_length=20)

    class Meta:
        app_label = "i18napp"


class Recipe(TranslatableModel):
    """Translated by django-parler."""

    code = models.CharField(max_length=20)
    translations = TranslatedFields(name=models.CharField(max_length=200))

    class Meta:
        app_label = "i18napp"
