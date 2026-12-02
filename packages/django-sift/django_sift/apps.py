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
        from sift.backends.handler import backends
        from sift.query import cursor, stopwords, synonyms
        from sift.query.rewrite import register_rewriter

        backends.configure(lambda: getattr(settings, "SEARCH_BACKENDS", {}))
        # Only cursors this site issued are accepted (see sift.query.cursor).
        cursor.set_secret(settings.SECRET_KEY)
        backends.cache_factory = result_cache
        checks.register(check_backends, "search")
        autodiscover_modules("search")
        tracking.connect()
        rewrites.connect()
        register_rewriter(rewrites.apply)
        synonyms.set_source(rewrites.index_synonyms)
        stopwords.set_source(rewrites.index_stopwords)
