"""Catching what a backend can't do before a visitor's search runs into it.

A backend refuses an unsupported feature with ``UnsupportedFeature`` when a
search is made, which is clear but late: in production, on a page nobody
tried against that engine. These checks make the searches a project is
known to run (each search profile, autocomplete, and whatever an
integration adds, such as every search form) and ask each backend the index
is routed to whether it would accept them: the backend validates the
search, and builds its request where it can without connecting. Nothing is
sent. A backend with ``OPTIONS["behave_like"]`` is also checked as that
engine, so a laptop on SQLite finds what production's Elasticsearch would
refuse.

Integrations run ``check()`` from their own tooling: Django's system checks
and ``manage.py sift check``.

The index's own fields are checked too: settings a backend can't honour
(an analyzer where the engine can't analyse per field, vectors without
vector search) are reported instead of silently ignored.
"""

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.backends.base.health import Issue, Level
from python_sift.exceptions import SiftError
from python_sift.query import rewrite
from python_sift.query.nodes import Autocomplete
from python_sift.query.profiles import MAIN
from python_sift.schema import popularity

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.schema.index import Index

__all__ = [
    "SAMPLE",
    "Searches",
    "check",
    "check_index",
    "check_search",
    "index_searches",
]

SAMPLE = "sample words"
"""The text checked searches look for; only its shape matters."""

type Searches = Callable[[type["Index"]], Iterable[tuple[str, "Search[Any]"]]]
"""Named searches to check for an index, e.g. one per search form."""


def check_index(index: type["Index"], backend: BaseBackend) -> list[Issue]:
    """Field settings ``backend`` can't honour."""
    issues: list[Issue] = []
    name = index._meta.name
    for field_name, declared in index.get_fields().items():
        inner = declared.element
        where = f"{name}.{field_name}"
        if getattr(inner, "analyzer", None) and not backend.features.has(
            Feature.TEXT_ANALYZERS
        ):
            issues.append(
                Issue(
                    Level.WARNING,
                    f"{where} has an analyzer, which {backend.alias!r} can't apply per "
                    "field; its text is analysed the engine's own way.",
                    hint="Use an engine with custom analyzers, or drop the analyzer.",
                    id="sift.W101",
                )
            )
        if getattr(inner, "language", None) and not backend.features.has(
            Feature.TEXT_STEMMING
        ):
            ignored = (
                f"{where} is in {inner.language!r}, but {backend.alias!r} can't "
                "analyse fields in their own language."
                if not backend.features.has(Feature.TEXT_LANGUAGE)
                else f"{where} is in {inner.language!r}; {backend.alias!r} splits "
                "its words for that language but doesn't stem them."
            )
            issues.append(
                Issue(
                    Level.WARNING,
                    ignored,
                    hint="Its words match as written, without stemming.",
                    id="sift.W102",
                )
            )
        if inner.type_name == "vector" and not backend.features.has(
            Feature.VECTOR_NEAREST
        ):
            issues.append(
                Issue(
                    Level.ERROR,
                    f"{where} is a vector field, but {backend.alias!r} has no vector "
                    "search.",
                    hint="Route the index to a backend with vectors, or enable them "
                    "in its OPTIONS where the engine offers them.",
                    id="sift.E102",
                )
            )
        if (
            inner.type_name == "geo_point"
            and declared.filterable
            and not backend.features.has(Feature.FILTER_GEO)
        ):
            issues.append(
                Issue(
                    Level.ERROR,
                    f"{where} is a filterable geo point, but {backend.alias!r} can't "
                    "filter by distance.",
                    id="sift.E103",
                )
            )
    return issues


def check_popularity(index: type["Index"]) -> list[Issue]:
    """Popularity fields without anything to read their values from."""
    if popularity.source is not None:
        return []
    return [
        Issue(
            Level.ERROR,
            f"{index._meta.name}.{field.name} has nothing measuring popularity, so "
            "its documents can't be indexed.",
            hint='In Django, add "django_sift.contrib.analytics" to INSTALLED_APPS, '
            'after "django_sift", and migrate; elsewhere, give '
            "python_sift.schema.popularity.use() a source.",
            id="sift.E105",
        )
        for field in popularity.fields_of(index)
        if not hasattr(index, f"prepare_{field.name}")
    ]


def index_searches(index: type["Index"]) -> list[tuple[str, "Search[Any]"]]:
    """The searches every index runs: text as each profile reads it, and
    autocomplete when the index has fields for it."""
    profiles = index.get_profiles()
    found: list[tuple[str, Search[Any]]] = []
    if MAIN not in profiles:
        # Text without a profile searches the searchable fields.
        found.append(("text search", index.search().query(SAMPLE)))
    for profile_name in profiles:
        found.append(
            (
                f"profile {profile_name!r}",
                index.search().query(SAMPLE, profile=profile_name),
            )
        )
    if any(getattr(f, "autocomplete", False) for f in index.get_fields().values()):
        found.append(("autocomplete", index.search().query(Autocomplete(SAMPLE))))
    return found


def check_search(
    search: "Search[Any]", backend: BaseBackend, *, what: str
) -> list[Issue]:
    """Whether ``backend`` (and the engine it behaves like) would take
    ``search``: validated, and built into a request where that needs no
    connection. Building errors other than refusals (a backend that must
    connect to build) aren't findings and are skipped."""
    issues: list[Issue] = []
    spec = search.spec
    targets = [backend] if backend.like is None else [backend, backend.like]
    for target in targets:
        try:
            # What runs is the resolved search: an integration's filter (a
            # Django queryset) may only reach a search engine resolved.
            checking = rewrite.checking.set(True)
            try:
                resolved = rewrite.resolve(search.index, spec, target)
            finally:
                rewrite.checking.reset(checking)
            target.validate(resolved, search.index)
            _build(target, search.index, resolved)
        except SiftError as exc:
            # The message already carries the exception's hint.
            issues.append(
                Issue(
                    Level.ERROR,
                    f"{search.index._meta.name}, {what}: {exc}",
                    id="sift.E101",
                )
            )
            break
    return issues


def _build(backend: BaseBackend, index: type["Index"], spec: Any) -> None:
    """Build ``backend``'s request for ``spec``, where it has a builder.
    Refusals (``SiftError``) propagate; anything else means it needs a
    connection to build, which a check doesn't make."""
    build = getattr(backend, "request", None)
    if not callable(build):
        return
    try:
        build(index, spec)
    except SiftError:
        raise
    except Exception:  # noqa: BLE001 - needs a connection to build; validate() spoke
        return


def check(
    indexes: Iterable[type["Index"]],
    backends: Callable[[str], BaseBackend],
    *,
    searches: Sequence[Searches] = (index_searches,),
) -> list[Issue]:
    """Every index against each backend it's routed to: its fields, and
    each of ``searches``. ``backends`` gives a backend by alias."""
    issues: list[Issue] = []
    for index in indexes:
        issues.extend(check_popularity(index))
        known: list[tuple[str, Search[Any]]] = []
        for source in searches:
            try:
                known.extend(source(index))
            except Exception as exc:  # noqa: BLE001 - a search that can't be made is a finding
                issues.append(
                    Issue(
                        Level.ERROR,
                        f"{index._meta.name}: making its searches "
                        f"({getattr(source, '__name__', source)}) failed: "
                        f"{type(exc).__name__}: {exc}",
                        id="sift.E104",
                    )
                )
        for alias in index._meta.backends:
            try:
                backend = backends(alias)
            except SiftError as exc:
                issues.append(Issue(Level.ERROR, str(exc), id="sift.E100"))
                continue
            issues.extend(check_index(index, backend))
            for what, search in known:
                issues.extend(check_search(search, backend, what=what))
    return issues
