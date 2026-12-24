"""System checks: backends' settings and health, and whether every backend
would take the searches the project runs (``python_sift.checks``), so an
unsupported feature fails ``manage.py check`` instead of a visitor's request.

The searches are each index's (profiles, autocomplete); each search page's
(managed forms, with the admin's adjustments when the database can be
read); each search view's in the URLconf, built as the view builds it for
a request (its form, filterset, ``get_base_search()``, highlights, the fields a
JSON view returns), including DRF's; and the console's search preview.
Each with nothing typed, and with text. Run ``manage.py check`` (or
``manage.py sift check``) with production's settings in CI; a development
backend with ``OPTIONS["behave_like"]`` checks as production's engine.

Whether the engines answer is asked only by ``manage.py check --deploy``:
every other ``check`` (each ``runserver`` start, each ``migrate``) would
otherwise wait on the network.

Everything ``python_sift.checks`` offers is here too, so ``sift.checks``
means the same with ``import python_sift as sift`` and ``import django_sift
as sift``.
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Any

from django.core import checks

from django_sift.forms import QueryField, SearchForm
from django_sift.forms.managed import default_form, forms_for
from python_sift import checks as sift_checks
from python_sift.backends.base.handler import backends
from python_sift.backends.base.health import Issue, Level
from python_sift.checks import *  # noqa: F403
from python_sift.exceptions import ConfigurationError, SiftError
from python_sift.query.search import Search
from python_sift.registry import registry
from python_sift.schema.index import Index

type Named = list[tuple[str, Search[Any]]]
"""Searches with what they're for, as ``python_sift.checks`` reports them."""


def _to_message(issue: Issue, alias: str = "") -> checks.CheckMessage:
    message_class = checks.Error if issue.level is Level.ERROR else checks.Warning
    return message_class(
        f"[{alias}] {issue.message}" if alias else issue.message,
        hint=issue.hint or None,
        id=(issue.id or "sift.E001").replace("sift.", "django_sift.", 1),
    )


def check_backend_settings(
    app_configs: Any = None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``SEARCH_BACKENDS`` entries that can't be made into backends."""
    messages: list[checks.CheckMessage] = []
    for alias in backends:
        try:
            backends[alias]
        except SiftError as exc:
            messages.append(checks.Error(str(exc), id="django_sift.E000"))
    return messages


def check_backends_reachable(
    app_configs: Any = None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """Each backend's own health (whether its engine answers); registered
    for ``check --deploy`` only."""
    messages: list[checks.CheckMessage] = []
    for alias in backends:
        try:
            backend = backends[alias]
        except SiftError:
            continue  # check_backend_settings reports it
        messages.extend(_to_message(issue, alias) for issue in backend.check())
    return messages


def _routed(patterns: Any) -> Iterator[Any]:
    for pattern in patterns:
        nested = getattr(pattern, "url_patterns", None)
        if nested is not None:
            yield from _routed(nested)
            continue
        callback = getattr(pattern, "callback", None)
        view = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
        if view is not None:
            yield view


def url_views() -> list[type[Any]]:
    """Every view class the URLconf routes to, once each."""
    from django.urls import get_resolver

    try:
        patterns = get_resolver().url_patterns
    except Exception:  # noqa: BLE001 - Django's URL check reports a broken URLconf
        return []
    return list(dict.fromkeys(_routed(patterns)))


def _texts(form_class: type[SearchForm]) -> list[str]:
    """The form's search boxes."""
    return [
        name
        for name, field in form_class.base_fields.items()
        if isinstance(field, QueryField)
    ]


def _view_search(
    view_class: type[Any], params: dict[str, str]
) -> tuple[Search[Any], Any, SearchForm]:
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
    return view.build_search(form), view, form


def views_searches(views: Sequence[type[Any]]) -> dict[type[Index], Named]:
    """Each search view's search (views with ``build_search``), with nothing
    typed and with text, by the index searched: built once for every index.
    Views whose search needs more than a URL can give (a customer from the
    session, a URL value) are skipped."""
    found: dict[type[Index], Named] = defaultdict(list)
    for view_class in views:
        if not callable(getattr(view_class, "build_search", None)):
            continue
        what = f"view {view_class.__module__}.{view_class.__qualname__}"
        try:
            empty, _, _ = _view_search(view_class, {})
        except Exception:  # noqa: BLE001 - needs a request this can't make up
            continue
        # A partition's index (sift.schema.partitions) is its base index's.
        index = getattr(empty.index, "_partition_of", None) or empty.index
        found[index].append((what, empty))
        form_class = getattr(view_class, "form_class", None) or default_form(index)
        texts = _texts(form_class)
        if not texts:
            continue
        try:
            typed, view, form = _view_search(
                view_class, dict.fromkeys(texts, sift_checks.SAMPLE)
            )
        except Exception:  # noqa: BLE001 - as above
            continue
        found[index].append((f"{what}, with text", typed))
        if callable(getattr(view, "get_fallbacks", None)):
            try:
                choices = view.get_fallbacks(form)
            except Exception:  # noqa: BLE001 - a fallback can also need request context
                continue
            for name, query in choices.items():
                found[index].append((f"{what}, fallback {name}", typed.query(query)))
    return found


def view_searches(index: type[Index]) -> Named:
    """The URLconf's views' searches of ``index`` (``views_searches``)."""
    return views_searches(url_views()).get(index, [])


def console_searches(index: type[Index]) -> Named:
    """The console's search preview, with text: the index's default form,
    matches highlighted. None without the console (no Django admin)."""
    from django.apps import apps

    if not apps.is_installed("django.contrib.admin"):
        return []
    from django_sift.console.search_preview import with_highlights

    form_class = default_form(index)
    form = form_class(data=dict.fromkeys(_texts(form_class), sift_checks.SAMPLE))
    form.is_valid()
    search = with_highlights(index, form.apply_to(index.search()), sift_checks.SAMPLE)
    return [("the console's search preview", search)]


def search_forms(
    index: type[Index], views: Sequence[type[Any]] | None = None
) -> Iterator[tuple[str, type[SearchForm]]]:
    """The forms searching ``index`` that the project serves: its managed
    ones (default included, with the admin's adjustments), then the forms of
    the URLconf's views (``views``, default read from the URLconf)."""
    # First: importing the URLconf's views registers their managed forms.
    views = url_views() if views is None else views
    seen = set()
    for managed in forms_for(index):
        seen.add(managed.form_class)
        yield f"search page {managed.key!r}", managed.form_class
    for view in views:
        form_class = getattr(view, "form_class", None)
        if (
            not isinstance(form_class, type)
            or not issubclass(form_class, SearchForm)
            or form_class in seen
            or getattr(getattr(form_class, "Meta", None), "index", None) is not index
        ):
            continue
        seen.add(form_class)
        yield f"form {form_class.__module__}.{form_class.__qualname__}", form_class


def form_searches(
    index: type[Index], views: Sequence[type[Any]] | None = None
) -> Named:
    """Each form's search with nothing typed, with text and with each filter phrase."""
    found: Named = []
    for what, form_class in search_forms(index, views):
        empty = form_class(data={}).apply_to(index.search())
        found.append((what, empty))
        for name, field in form_class.base_fields.items():
            if isinstance(field, QueryField) and field.param.extract is not None:
                where = f"{what}, {form_class.__name__}.{name}"
                try:
                    samples = field.param.extract.sample_searches(empty)
                except ConfigurationError as exc:
                    raise ConfigurationError(f"{where}: {exc}") from exc
                found.extend(
                    (f"{where}, filter phrase {phrase!r}", search)
                    for phrase, search in samples
                )
        if texts := _texts(form_class):
            typed = dict.fromkeys(texts, sift_checks.SAMPLE)
            found.append(
                (
                    f"{what}, with text",
                    form_class(data=typed).apply_to(index.search()),
                )
            )
    return found


def find_issues(
    indexes: list[type[Index]] | None = None, using: Any = None
) -> list[Issue]:
    """Every index's searches and forms against its backends (``using``: a
    ``BackendHandler``, default the configured one). The URLconf is read,
    and its views' searches built, once for all indexes."""
    handler = using if using is not None else backends
    views = url_views()
    by_index = views_searches(views)
    return sift_checks.check(
        indexes
        if indexes is not None
        else sorted(registry, key=lambda i: i._meta.name),
        handler.__getitem__,
        searches=(
            sift_checks.index_searches,
            lambda index: form_searches(index, views),
            lambda index: by_index.get(index, []),
            console_searches,
        ),
    )


def check_searches(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    return [_to_message(issue) for issue in find_issues()]


def check_caches(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    """The caches processes share: the coordination cache, outside DEBUG,
    and the throttle's when ``SEARCH_THROTTLE`` is set."""
    from django.conf import settings

    from django_sift import throttling
    from django_sift.coordination import cache_alias, shared

    messages: list[checks.CheckMessage] = []
    alias = cache_alias()
    if not settings.DEBUG and not shared(alias):
        messages.append(
            checks.Warning(
                f"The coordination cache {alias!r} isn't shared between processes: "
                "with several workers, changes made in the search console reach "
                "only the worker that saved them.",
                hint="Point SEARCH_COORDINATION_CACHE (or CACHES['default']) at a "
                "cache all processes share, such as Redis, Memcached or the "
                "database cache.",
                id="django_sift.W030",
            )
        )
    if not throttling.config():
        return messages
    throttle_alias = throttling.throttle_cache_alias()
    found = shared(throttle_alias)
    hint = (
        "Set SEARCH_THROTTLE['cache'] or SEARCH_COORDINATION_CACHE to a cache "
        "all processes share, such as Redis or Memcached."
    )
    if found is None:
        messages.append(
            checks.Error(
                f"SEARCH_THROTTLE counts requests in the dummy cache "
                f"{throttle_alias!r}, which keeps nothing: nothing is throttled.",
                hint=hint,
                id="django_sift.E031",
            )
        )
    elif not found:
        messages.append(
            checks.Warning(
                f"SEARCH_THROTTLE counts requests in the local-memory cache "
                f"{throttle_alias!r}: each process counts on its own, so a client "
                "gets the rate once per worker.",
                hint=hint,
                id="django_sift.W031",
            )
        )
    return messages
