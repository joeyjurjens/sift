from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AnalyticsConfig(AppConfig):
    name = "django_sift.contrib.analytics"
    label = "django_sift_analytics"
    verbose_name = _("Search analytics")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django_sift.contrib.analytics import receivers, recording
        from django_sift.suggestions import searches

        receivers.connect()
        if recording.popular_searches not in searches.sources:
            searches.sources.append(recording.popular_searches)
