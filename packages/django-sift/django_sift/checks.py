"""System checks: backends' own health, and whether every backend would take
the searches the project runs (``sift.checks``), so an unsupported feature
fails ``manage.py check`` instead of a visitor's request.

The searches are each index's (profiles, autocomplete); each search page's
(managed forms, with the admin's adjustments when the database can be
read); each search view's in the URLconf, built as the view builds it for
a request (its form, filterset, ``get_base_search()``, highlights, the fields a
JSON view returns), including DRF's; and the console's search preview.
Each with nothing typed, and with text. Run ``manage.py check`` (or
``manage.py sift check``) with production's settings in CI; a development
backend with ``OPTIONS["behave_like"]`` checks as production's engine.
"""

from collections.abc import Iterator
from typing import Any

from django.core import checks

from sift import checks as sift_checks
from sift.backends.base.handler import backends
from sift.backends.base.health import Issue, Level
from sift.exceptions import SiftError
from sift.query.search import Search
from sift.registry import registry
from sift.schema.index import Index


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


def _search_views() -> list[type[Any]]:
    """The URLconf's views that build searches (``build_search``)."""
    from django.urls import get_resolver

    try:
        patterns = get_resolver().url_patterns
    except Exception:  # noqa: BLE001 - Django's URL check reports a broken URLconf
        return []
    found = []
    for view in _views(patterns):
        if callable(getattr(view, "build_search", None)) and view not in found:
            found.append(view)
    return found


def _view_search(view_class: type[Any], params: dict[str, str]) -> Search[Any]:
    """The search ``view_class`` builds for a GET with ``params``, from an
    anonymous visitor."""
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    request = RequestFactory().get("/", params)
    request.user = AnonymousUser()
    view = view_class()
    initialize = getattr(view, "initialize_request", None)
    if callable(initialize):  # DRF: its own Request around Django's
        view.args, view.kwargs, view.format_kwarg = (), {}, None
        view.request = initialize(request)
    else:
        view.setup(request)
    form = view.get_form()
    form.is_valid()
    return view.build_search(form)


def view_searches(index: type[Index]) -> list[tuple[str, Search[Any]]]:
    """Each search view's search of ``index``, with nothing typed and with
    text. Views whose search needs more than a URL can give (a customer
    from the session, a URL value) are skipped."""
    from django_sift.forms import QueryField

    found: list[tuple[str, Search[Any]]] = []
    for view_class in _search_views():
        what = f"view {view_class.__module__}.{view_class.__qualname__}"
        try:
            empty = _view_search(view_class, {})
        except Exception:  # noqa: BLE001 - needs a request this can't make up
            continue
        searched = empty.index
        # A partition's index (sift.schema.partitions) is its base index's.
        if (getattr(searched, "_partition_of", None) or searched) is not index:
            continue
        found.append((what, empty))
        form_class = getattr(view_class, "form_class", None)
        if form_class is None:
            from django_sift import managed_forms

            form_class = managed_forms.default_form(index)
        texts = [
            name
            for name, field in form_class.base_fields.items()
            if isinstance(field, QueryField)
        ]
        if texts:
            try:
                typed = _view_search(
                    view_class, dict.fromkeys(texts, sift_checks.SAMPLE)
                )
            except Exception:  # noqa: BLE001 - as above
                continue
            found.append((f"{what}, with text", typed))
    return found


def console_searches(index: type[Index]) -> list[tuple[str, Search[Any]]]:
    """The console's search preview, with text: the index's default form,
    matches highlighted. None without the console (no Django admin)."""
    from django.apps import apps

    if not apps.is_installed("django.contrib.admin"):
        return []
    from django_sift import managed_forms
    from django_sift.console.preview import with_highlights
    from django_sift.forms import QueryField

    form_class = managed_forms.default_form(index)
    texts = [
        name
        for name, field in form_class.base_fields.items()
        if isinstance(field, QueryField)
    ]
    form = form_class(data=dict.fromkeys(texts, sift_checks.SAMPLE))
    form.is_valid()
    search = with_highlights(index, form.get_search(index.search()), sift_checks.SAMPLE)
    return [("the console's search preview", search)]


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
        searches=(
            sift_checks.index_searches,
            form_searches,
            view_searches,
            console_searches,
        ),
    )


def check_searches(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    return [_to_message(issue) for issue in find_issues()]
