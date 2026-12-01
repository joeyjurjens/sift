from typing import Any

from django.core import checks

from django_sift.core.backends.base import Issue, Level
from django_sift.core.backends.handler import backends
from django_sift.core.exceptions import SiftError


def _to_message(issue: Issue, alias: str) -> checks.CheckMessage:
    message_class = checks.Error if issue.level is Level.ERROR else checks.Warning
    return message_class(
        f"[{alias}] {issue.message}",
        hint=issue.hint or None,
        id=issue.id or "django_sift.E001",
    )


def check_backends(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    messages: list[checks.CheckMessage] = []
    for alias in backends:
        try:
            backend = backends[alias]
        except SiftError as exc:
            messages.append(checks.Error(str(exc), id="django_sift.E000"))
            continue
        messages.extend(_to_message(issue, alias) for issue in backend.check())
    return messages
