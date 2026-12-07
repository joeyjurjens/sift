"""Translation sources for Django projects (``python_sift.schema.translations``).

django-sift picks the project's i18n package when it starts:
``SEARCH_TRANSLATIONS = "path.to.Source"`` (a class or an instance) if set,
else an adapter for each package installed (django-modeltranslation,
django-parler, and those other packages add with ``add_adapter()``, as
django-sift-wagtail does for Wagtail's localized pages), combined, else the
plain source: the site's ``LANGUAGES``, the request's language and columns
per language (``title_nl``) for fields marked ``translate=True``. A package
can also replace the source in its ``AppConfig.ready()``:
``python_sift.schema.translations.register(MySource())``.
"""

from collections.abc import Collection, Sequence
from typing import Any

from django.apps import apps
from django.conf import settings
from django.utils import translation
from django.utils.module_loading import import_string

from python_sift.schema import translations
from python_sift.schema.translations import Columns, Combined, TranslationSource


def site_languages() -> tuple[str, ...]:
    return tuple(code for code, _name in settings.LANGUAGES)


class DjangoColumns(Columns):
    """The plain source: ``LANGUAGES``, ``LANGUAGE_CODE``, the request's
    language, and a column per language (``title_nl``) for fields marked
    ``translate=True``."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("default", settings.LANGUAGE_CODE.split("-")[0])
        kwargs.setdefault("active", translation.get_language)
        super().__init__(site_languages(), **kwargs)


class ModelTranslation:
    """django-modeltranslation: registered models' fields, a column per
    language (``title_nl``)."""

    def languages(self) -> Sequence[str]:
        from modeltranslation import settings as mt

        return tuple(mt.AVAILABLE_LANGUAGES)

    def default_language(self) -> str:
        from modeltranslation import settings as mt

        return mt.DEFAULT_LANGUAGE

    def active_language(self) -> str | None:
        return translation.get_language()

    def translated_fields(self, cls: type) -> Collection[str]:
        from modeltranslation.translator import NotRegistered, translator

        try:
            model: Any = cls
            return tuple(translator.get_options_for_model(model).all_fields)
        except NotRegistered:
            return ()

    def value(self, obj: Any, name: str, language: str) -> Any:
        from modeltranslation.utils import build_localized_fieldname

        return getattr(obj, build_localized_fieldname(name, language), None)


class Parler:
    """django-parler: translated fields kept in a translations table."""

    def languages(self) -> Sequence[str]:
        return site_languages()

    def default_language(self) -> str:
        from parler import appsettings

        return appsettings.PARLER_DEFAULT_LANGUAGE_CODE.split("-")[0]

    def active_language(self) -> str | None:
        return translation.get_language()

    def translated_fields(self, cls: type) -> Collection[str]:
        meta = getattr(cls, "_parler_meta", None)
        return tuple(meta.get_all_fields()) if meta is not None else ()

    def value(self, obj: Any, name: str, language: str) -> Any:
        return obj.safe_translation_getter(
            name, language_code=language, any_language=False
        )


_adapters: list[TranslationSource] = []
"""Adapters other packages added (``add_adapter``)."""
_installed: TranslationSource | None = None
"""The source ``install()`` registered, while it's still the project's."""


def add_adapter(adapter: TranslationSource) -> None:
    """Add a package's adapter to the sources django-sift combines: called
    from the package's ``AppConfig.ready()`` (django-sift-wagtail adds
    Wagtail's locales), before or after django-sift's own, whichever order
    the apps are in. ``SEARCH_TRANSLATIONS`` still overrides them all."""
    _adapters.append(adapter)
    if _installed is not None and translations.source() is _installed:
        _register_configured()


def configured() -> TranslationSource:
    """The project's source: ``SEARCH_TRANSLATIONS``, else the adapters
    packages added and those for the i18n packages installed, else the
    plain one."""
    chosen = getattr(settings, "SEARCH_TRANSLATIONS", None)
    if chosen is not None:
        found = import_string(chosen) if isinstance(chosen, str) else chosen
        return found() if isinstance(found, type) else found
    adapters = list(_adapters)
    if apps.is_installed("modeltranslation"):
        adapters.append(ModelTranslation())
    if apps.is_installed("parler"):
        adapters.append(Parler())
    # The plain source last: fields marked translate=True read its columns.
    return Combined(*adapters, DjangoColumns()) if adapters else DjangoColumns()


def install() -> None:
    """Register the project's source, unless a package registered its own."""
    if translations.source() is None:
        _register_configured()


def _register_configured() -> None:
    global _installed
    _installed = configured()
    translations.register(_installed)
