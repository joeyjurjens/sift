"""The daily prune as a Django task, for projects that schedule tasks
rather than cron. Uses ``django.tasks`` (Django 6.0+) or the ``django-tasks``
backport; importing this module raises ``ImportError`` without either."""

try:
    from django.tasks import task
except ImportError:  # Django < 6.0
    from django_tasks import task


@task
def prune_search_analytics() -> None:
    """Remove counts older than the retention period and refresh the
    popularity of indexed documents; schedule it daily."""
    from django_sift.contrib.analytics.popularity import refresh_all
    from django_sift.contrib.analytics.recording import prune

    prune()
    if errors := refresh_all().errors:
        raise RuntimeError(
            "Couldn't refresh the popularity in "
            + "; ".join(f"{name}: {error}" for name, error in errors.items())
        )
