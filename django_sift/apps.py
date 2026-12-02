from django.apps import AppConfig


class SiftConfig(AppConfig):
    name = "django_sift"
    verbose_name = "Sift"

    def ready(self) -> None:
        from django.conf import settings
        from django.core import checks
        from django.utils.module_loading import autodiscover_modules

        from django_sift import rewrites, tracking
        from django_sift.cache import result_cache
        from django_sift.checks import check_backends
        from django_sift.core.backends.handler import backends
        from django_sift.core.query.rewrite import register_rewriter

        backends.configure(lambda: getattr(settings, "SEARCH_BACKENDS", {}))
        backends.cache_factory = result_cache
        checks.register(check_backends, "search")
        autodiscover_modules("search")
        tracking.connect()
        rewrites.connect()
        register_rewriter(rewrites.apply)
