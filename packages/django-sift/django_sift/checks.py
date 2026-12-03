"""System checks: backends' own health, and whether every backend would take
the searches the project runs (``sift.checks``), so an unsupported feature
fails ``manage.py check`` instead of a visitor's request.

The searches are each index's (profiles, autocomplete) and each search
form's the project serves (managed forms, and the forms of the URLconf's
views), with the admin's adjustments when the database can be read: a form
with nothing typed, and with text. Run ``manage.py check`` (or
``manage.py sift check``) with production's settings in CI; a development
backend with ``OPTIONS["behave_like"]`` checks as production's engine.
"""

from collections.abc import Iterator
from typing import Any

from django.core import checks

from sift import checks as sift_checks
from sift.backends.base import Issue, Level
from sift.backends.handler import backends
from sift.exceptions import SiftError
from sift.index import Index
from sift.query.search import Search
from sift.registry import registry


def _to_message(issue: Issue, alias: str = "") -> checks.CheckMessage:
    message_class = checks.Error if issue.level is Level.ERROR else checks.Warning
    return message_class(
        f"[{alias}] {issue.message}" if alias else issue.message,
        hint=issue.hint or None,
        id=(issue.id or "sift.E001").replace("sift.", "django_sift.", 1),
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


def _views(patterns: Any) -> Iterator[Any]:
    """Every view class the URLconf routes to."""
    for pattern in patterns:
        nested = getattr(pattern, "url_patterns", None)
        if nested is not None:
            yield from _views(nested)
            continue
        callback = getattr(pattern, "callback", None)
        view = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
        if view is not None:
            yield view


def _page_forms() -> list[type[Any]]:
    """The search forms the URLconf's views use (``form_class``)."""
    from django.urls import get_resolver

    from django_sift.forms import SearchForm

    try:
        patterns = get_resolver().url_patterns
    except Exception:  # noqa: BLE001 - Django's URL check reports a broken URLconf
        return []
    found = []
    for view in _views(patterns):
        form_class = getattr(view, "form_class", None)
        if (
            isinstance(form_class, type)
            and issubclass(form_class, SearchForm)
            and form_class not in found
        ):
            found.append(form_class)
    return found


def search_forms(index: type[Index]) -> Iterator[tuple[str, type[Any]]]:
    """The forms searching ``index`` that the project serves: its managed
    ones (default included, with the admin's adjustments), then the forms of
    the URLconf's views."""
    from django_sift import managed_forms

    # First: importing the URLconf's views registers their managed forms.
    pages = _page_forms()
    seen = set()
    for managed in managed_forms.forms_for(index):
        seen.add(managed.form_class)
        yield f"search page {managed.key!r}", managed.form_class
    for form_class in pages:
        meta = getattr(form_class, "Meta", None)
        if form_class in seen or getattr(meta, "index", None) is not index:
            continue
        seen.add(form_class)
        yield f"form {form_class.__module__}.{form_class.__qualname__}", form_class


def form_searches(index: type[Index]) -> list[tuple[str, Search[Any]]]:
    """Each search form's search, with nothing typed and with text."""
    from django_sift.forms import QueryField

    found: list[tuple[str, Search[Any]]] = []
    for what, form_class in search_forms(index):
        texts = [
            name
            for name, field in form_class.base_fields.items()
            if isinstance(field, QueryField)
        ]
        found.append((what, form_class(data={}).get_search(index.search())))
        if texts:
            typed = dict.fromkeys(texts, sift_checks.SAMPLE)
            found.append(
                (
                    f"{what}, with text",
                    form_class(data=typed).get_search(index.search()),
                )
            )
    return found


def find_issues(
    indexes: list[type[Index]] | None = None, using: Any = None
) -> list[Issue]:
    """Every index's searches and forms against its backends (``using``: a
    ``BackendHandler``, default the configured one)."""
    handler = using if using is not None else backends
    return sift_checks.check(
        indexes
        if indexes is not None
        else sorted(registry, key=lambda i: i._meta.name),
        handler.__getitem__,
        searches=(sift_checks.index_searches, form_searches),
    )


def check_searches(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    return [_to_message(issue) for issue in find_issues()]
