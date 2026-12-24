from typing import Any

from django.apps import AppConfig

AUTODISCOVER_MODULE = "sift"
"""The module django-sift imports from every installed app at startup."""


class SiftConfig(AppConfig):
    name = "django_sift"
    verbose_name = "Sift"

    def ready(self) -> None:
        from django.conf import settings
        from django.core import checks
        from django.core.signals import setting_changed
        from django.utils.module_loading import autodiscover_modules

        from django_sift import configuration, orm
        from django_sift.cache import result_cache
        from django_sift.checks import (
            check_backend_settings,
            check_backends_reachable,
            check_caches,
            check_searches,
        )
        from django_sift.configuration import rewrites
        from django_sift.indexing import tracking
        from python_sift.backends.base.handler import backends
        from python_sift.query import (
            curation,
            cursor,
            popularity,
            ranking_rules,
            rewrite,
            stopwords,
            synonyms,
        )
        from python_sift.query.rewrite import register_resolver

        backends.configure(lambda: getattr(settings, "SEARCH_BACKENDS", {}))
        setting_changed.connect(settings_changed, dispatch_uid="sift-settings")
        # The project's i18n package, so translated fields follow it.
        from django.utils import translation

        from django_sift.translations import install

        install()
        # Language partitions prepare documents with their language active,
        # so translated model fields give that language's value.
        from python_sift.schema import partitions

        partitions.activate = translation.override
        # Only cursors this site issued are accepted (see sift.query.cursor).
        cursor.set_secret(settings.SECRET_KEY)
        backends.cache_factory = result_cache
        checks.register(check_backend_settings, "search")
        # Asks each engine over the network: not on every runserver start.
        checks.register(check_backends_reachable, "search", deploy=True)
        checks.register(check_searches, "search")
        checks.register(check_caches, "caches")
        # Each app's sift.py: its indexes, registered with @sift.register.
        autodiscover_modules(AUTODISCOVER_MODULE)
        tracking.connect()
        rewrites.connect()
        configuration.connect()
        # A queryset filter as document ids, on backends that can't run SQL.
        register_resolver(orm.resolve)
        # Both read the ORM: from async searches, as Django runs ORM calls.
        rewrite.run_blocking = rewrites.run_blocking
        # The admin's rules; each kind runs in its own order, whichever is used first.
        ranking_rules.rules.use(rewrites.index_ranking_rules)
        curation.rules.use(rewrites.index_curations)
        stopwords.rules.use(rewrites.index_stopwords)
        synonyms.rules.use(rewrites.index_synonyms)
        popularity.not_stored = rewrites.not_stored


def settings_changed(setting: str, value: Any, **kwargs: Any) -> None:
    """Follow ``override_settings`` (and ``settings`` in pytest-django):
    backends made from the old ``SEARCH_BACKENDS`` are closed, and cursors
    are signed with the new ``SECRET_KEY``."""
    from python_sift.backends.base.handler import backends
    from python_sift.query import cursor

    if setting == "SEARCH_BACKENDS":
        backends.close_all()
    elif setting == "SECRET_KEY":
        cursor.set_secret(value)
