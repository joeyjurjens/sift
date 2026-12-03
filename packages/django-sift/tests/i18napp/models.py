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


class Gadget(models.Model):
    """Columns per language, as an in-house i18n package adds them (the
    languages docs' example)."""

    sku = models.CharField(max_length=20)
    title_en = models.CharField(max_length=200)
    title_nl = models.CharField(max_length=200, blank=True)
    title_de = models.CharField(max_length=200, blank=True)
    category_en = models.CharField(max_length=100, blank=True)
    category_nl = models.CharField(max_length=100, blank=True)
    category_de = models.CharField(max_length=100, blank=True)

    class Meta:
        app_label = "i18napp"
