from django.apps import AppConfig

BOOKKEEPING = (
    "path",
    "depth",
    "numchild",
    "url_path",
    "translation_key",
    "draft_title",
    "locked",
    "show_in_menus",
    "latest_revision_created_at",
)
"""Wagtail's page tree, menu, revision and translation bookkeeping: filtered
on by Wagtail itself, never something to offer visitors in a search page or
to show in the console's result cards."""


class SiftWagtailConfig(AppConfig):
    name = "django_sift_wagtail"
    label = "sift_wagtail"
    verbose_name = "sift for Wagtail"

    def ready(self) -> None:
        from django_sift import thumbnails, translations
        from django_sift_modelsearch import indexes
        from django_sift_wagtail.thumbnails import WagtailImages
        from django_sift_wagtail.translations import WagtailLocales

        indexes.hide_from_forms(*BOOKKEEPING)
        translations.add_adapter(WagtailLocales())
        thumbnails.add_adapter(WagtailImages())
