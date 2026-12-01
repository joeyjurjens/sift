"""The task behind ``SEARCH_INDEXING = {"mode": "task"}``.

Uses ``django.tasks`` (Django 6.0+) or the ``django-tasks`` backport. Its
arguments are plain strings so any task backend can serialize them.
"""

try:
    from django.tasks import task
except ImportError:  # Django < 6.0
    try:
        from django_tasks import task  # ty: ignore[import-not-found]
    except ImportError as exc:
        from django.core.exceptions import ImproperlyConfigured

        raise ImproperlyConfigured(
            'SEARCH_INDEXING["mode"] = "task" needs Django 6.0+ or the '
            "django-tasks package."
        ) from exc


@task
def sync_index(name: str, changes: dict[str, str]) -> None:
    """Sync recorded changes (primary key -> document id) of index ``name``."""
    from .tracking import sync

    sync(name, changes)
