"""The prune as a Django task, for projects that schedule tasks rather
than cron. Uses ``django.tasks`` (Django 6.0+) or the ``django-tasks``
backport; importing this module raises ``ImportError`` without either."""

try:
    from django.tasks import task
except ImportError:  # Django < 6.0
    from django_tasks import task


@task
def prune_search_analytics() -> None:
    """Remove counts older than the retention period; schedule it daily."""
    from django_sift.contrib.analytics.recording import prune

    prune()
