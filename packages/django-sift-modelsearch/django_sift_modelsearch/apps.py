from django.apps import AppConfig, apps

BACKEND = "django_sift_modelsearch.backend"


def uses_sift() -> bool:
    """Whether a modelsearch backend is this package's (``MODELSEARCH_BACKENDS``,
    or ``WAGTAILSEARCH_BACKENDS`` in Wagtail: modelsearch's app config reads
    whichever applies)."""
    from modelsearch.conf import get_app_config

    configured = get_app_config().get_search_backend_config()
    return any(
        str(entry.get("BACKEND", "")).startswith(BACKEND)
        for entry in configured.values()
    )


class SiftModelSearchConfig(AppConfig):
    name = "django_sift_modelsearch"
    label = "sift_modelsearch"
    verbose_name = "sift for django-modelsearch"

    def ready(self) -> None:
        from django.core import checks as django_checks

        from django_sift_modelsearch import checks, indexes

        django_checks.register(checks.check_indexes)
        django_checks.register(checks.check_auto_update)

        # Listed after django_sift, so the project's sift.py indexes are
        # registered by now and win over made ones.
        installed = [config.name for config in apps.get_app_configs()]
        if installed.index("django_sift") > installed.index(self.name):
            from django.core.exceptions import ImproperlyConfigured

            raise ImproperlyConfigured(
                "Put django_sift_modelsearch after django_sift in INSTALLED_APPS."
            )
        if not uses_sift():
            return
        # Made at start-up, so sift's change tracking follows them from the
        # first save, and the console lists them.
        for model in apps.get_models():
            if indexes.is_indexed(model) and indexes.root_of(model) is model:
                indexes.index_for(model)
