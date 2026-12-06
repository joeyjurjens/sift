from django.apps import AppConfig

BOOKKEEPING = (
    "path",
    "depth",
    "numchild",
    "url_path",
    "translation_key",
    "draft_title",
    "locked",
)
"""Wagtail's page tree and translation bookkeeping: filtered on by Wagtail
itself, never something to offer visitors in a search page."""


class SiftWagtailConfig(AppConfig):
    name = "django_sift_wagtail"
    label = "sift_wagtail"
    verbose_name = "sift for Wagtail"

    def ready(self) -> None:
        from django_sift import translations
        from django_sift_modelsearch import indexes
        from django_sift_wagtail.translations import WagtailLocales

        indexes.hide_from_forms(*BOOKKEEPING)
        translations.add_adapter(WagtailLocales())
