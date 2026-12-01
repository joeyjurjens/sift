from django.apps import AppConfig


class SiftConfig(AppConfig):
    name = "django_sift"
    verbose_name = "Sift"

    def ready(self) -> None:
        from django.conf import settings
        from django.core import checks
        from django.utils.module_loading import autodiscover_modules

        from . import tracking
        from .checks import check_backends
        from .core.backends.handler import backends

        backends.configure(lambda: getattr(settings, "SEARCH_BACKENDS", {}))
        checks.register(check_backends, "search")
        autodiscover_modules("search")
        tracking.connect()
