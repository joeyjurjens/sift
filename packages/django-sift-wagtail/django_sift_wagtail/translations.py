"""Wagtail's localized pages and snippets as a translation source
(``python_sift.schema.translations``): added to django-sift's sources when the app
loads, so indexes of ``TranslatableMixin`` models store each object's
language and searches find their language's objects."""

from collections.abc import Collection, Sequence
from typing import Any

from django.conf import settings
from django.utils import translation

from wagtail.models import TranslatableMixin


class WagtailLocales:
    """An object per language (``TranslatableMixin``), each with its locale.
    The languages are ``WAGTAIL_CONTENT_LANGUAGES``, else ``LANGUAGES``."""

    def languages(self) -> Sequence[str]:
        found = (
            getattr(settings, "WAGTAIL_CONTENT_LANGUAGES", None) or settings.LANGUAGES
        )
        return tuple(code for code, _name in found)

    def default_language(self) -> str:
        return settings.LANGUAGE_CODE.split("-")[0]

    def active_language(self) -> str | None:
        return translation.get_language()

    def translated_fields(self, cls: type) -> Collection[str]:
        return ()

    def value(self, obj: Any, name: str, language: str) -> Any:
        return None

    def has_object_languages(self, cls: type) -> bool:
        return issubclass(cls, TranslatableMixin)

    def language_of(self, obj: Any) -> str | None:
        locale = getattr(obj, "locale", None)
        return getattr(locale, "language_code", None)
