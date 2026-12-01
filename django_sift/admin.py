"""Admin pages for search: index overview and detail, a search sandbox, job history.

Indexes live in code, so "Search indexes" is backed by the registry and the
backends rather than a table. Viewing needs ``django_sift.view_indexjob``;
running jobs needs ``django_sift.add_indexjob``.
"""

import json
import pprint
import time
from dataclasses import dataclass, field
from typing import Any

from django.contrib import admin, messages
from django.contrib.auth.models import AnonymousUser, PermissionsMixin
from django.core.exceptions import PermissionDenied
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse

from .core.backends.handler import backends
from .core.exceptions import SiftError
from .core.facets import TermsFacet
from .core.fields import Field, ListField, TextField
from .core.index import Index
from .core.query import Node, Q
from .core.registry import registry
from .core.results import Results
from .core.sorting import Sort, score
from .jobs import start_job
from .models import IndexJob, SearchIndex

VIEW_PERMISSION = "django_sift.view_indexjob"
RUN_PERMISSION = "django_sift.add_indexjob"


def has_perm(request: HttpRequest, permission: str) -> bool:
    user = request.user
    return isinstance(user, PermissionsMixin | AnonymousUser) and user.has_perm(
        permission
    )


def _bounded_int(raw: str | None, *, default: int, lowest: int, highest: int) -> int:
    try:
        return min(max(int(raw or default), lowest), highest)
    except ValueError:
        return default


@dataclass
class BackendStatus:
    alias: str
    documents: int | None = None
    error: str = ""
    features: dict[str, Any] = field(default_factory=dict)


def backend_status(index: type[Index], alias: str) -> BackendStatus:
    status = BackendStatus(alias)
    try:
        backend = backends[alias]
        status.features = backend.features.as_dict()
        status.documents = index.search().using(alias).page(1, size=1).execute().total
    except Exception as exc:  # noqa: BLE001 - shown to the admin as the backend's state
        status.error = f"{type(exc).__name__}: {exc}"
    return status


def field_rows(index: type[Index]) -> list[dict[str, Any]]:
    rows = []
    for name, declared in index.get_fields().items():
        element = declared.inner if isinstance(declared, ListField) else declared
        roles = [
            role
            for role in ("searchable", "filterable", "facetable", "sortable")
            if getattr(declared, role)
        ]
        rows.append(
            {
                "name": name,
                "type": element.type_name
                + ("[]" if isinstance(declared, ListField) else ""),
                "roles": roles,
                "null": declared.null,
                "boost": declared.boost if isinstance(declared, TextField) else None,
                "description": declared.description,
            }
        )
    return rows


def _decode(field: Field[Any], raw: str) -> Any:
    element = field.inner if isinstance(field, ListField) else field
    return element.from_json(raw)


def parse_filters(index: type[Index], text: str) -> list[Node]:
    """Sandbox filters: one ``field__lookup=value`` per line, values typed per field.

    ``in`` takes comma-separated values, ``range`` two (``1,10``) and
    ``isnull`` true/false.
    """
    nodes = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        key, separator, raw = line.partition("=")
        if not separator:
            raise ValueError(f"Line {line_number}: expected field__lookup=value.")
        key, raw = key.strip(), raw.strip()
        name, _, lookup = key.partition("__")
        declared = index.get_field(name)
        if lookup == "isnull":
            value: Any = raw.lower() in ("1", "true", "yes")
        elif lookup in ("in", "range"):
            value = [_decode(declared, part.strip()) for part in raw.split(",")]
        else:
            value = _decode(declared, raw)
        nodes.append(Q(**{key: value}))
    return nodes


@dataclass
class Sandbox:
    """A search run from the admin, with everything needed to show it."""

    backend: str
    query: str = ""
    filters: str = ""
    facets: list[str] = field(default_factory=list)
    sort: str = ""
    size: int = 10
    results: Results[Any] | None = None
    error: str = ""
    milliseconds: float | None = None
    request: str = ""
    response: str = ""

    def run(self, index: type[Index]) -> None:
        try:
            search = index.search(self.query or None).using(self.backend)
            search = search.filter(*parse_filters(index, self.filters))
            search = search.facet(*(TermsFacet(name) for name in self.facets))
            if self.sort == "_score":
                search = search.order_by(score.desc())
            elif self.sort:
                search = search.order_by(
                    Sort(self.sort.lstrip("-"), descending=self.sort.startswith("-"))
                )
            search = search.page(1, size=self.size)
            backend = backends[self.backend]
            started = time.perf_counter()
            self.results = search.execute()
            self.milliseconds = (time.perf_counter() - started) * 1000
            build_request = getattr(backend, "request", None)
            if callable(build_request):
                self.request = json.dumps(
                    build_request(index, search.spec), indent=2, default=str
                )
            self.response = pprint.pformat(self.results.raw, width=100, compact=True)
        except (SiftError, ValueError, TypeError) as exc:
            self.error = f"{type(exc).__name__}: {exc}"


@admin.register(SearchIndex)
class SearchIndexAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        return has_perm(request, VIEW_PERMISSION)

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return has_perm(request, VIEW_PERMISSION)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def get_urls(self) -> list[URLPattern]:
        view = self.admin_site.admin_view
        return [
            path(
                "", view(self.overview_view), name="django_sift_searchindex_changelist"
            ),
            path(
                "<str:name>/",
                view(self.detail_view),
                name="django_sift_searchindex_detail",
            ),
            path(
                "<str:name>/run/",
                view(self.run_view),
                name="django_sift_searchindex_run",
            ),
        ]

    def _context(
        self, request: HttpRequest, title: str, **extra: Any
    ) -> dict[str, Any]:
        return {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": title,
            "can_run": has_perm(request, RUN_PERMISSION),
            **extra,
        }

    def _index(self, request: HttpRequest, name: str) -> type[Index]:
        if not self.has_view_permission(request):
            raise PermissionDenied
        if name not in registry:
            raise Http404(f"No search index {name!r}.")
        return registry.get(name)

    @staticmethod
    def _source_label(index: type[Index]) -> str:
        get_model = getattr(index, "get_model", None)
        return get_model()._meta.label if callable(get_model) else ""

    def overview_view(self, request: HttpRequest) -> HttpResponse:
        if not self.has_view_permission(request):
            raise PermissionDenied
        rows = []
        for index in sorted(registry, key=lambda index: index._meta.name):
            name = index._meta.name
            rows.append(
                {
                    "name": name,
                    "description": index._meta.description,
                    "source": self._source_label(index),
                    "backends": [
                        backend_status(index, alias) for alias in index._meta.backends
                    ],
                    "last_job": IndexJob.objects.filter(index_name=name).first(),
                    "url": reverse("admin:django_sift_searchindex_detail", args=[name]),
                }
            )
        return TemplateResponse(
            request,
            "admin/django_sift/searchindex/overview.html",
            self._context(request, "Search indexes", rows=rows),
        )

    def detail_view(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self._index(request, name)
        aliases = list(index._meta.backends)
        sandbox = None
        if "sandbox" in request.GET:
            backend = request.GET.get("backend", aliases[0])
            if backend not in backends:
                backend = aliases[0]
            sandbox = Sandbox(
                backend=backend,
                query=request.GET.get("q", ""),
                filters=request.GET.get("filters", ""),
                facets=request.GET.getlist("facets"),
                sort=request.GET.get("sort", ""),
                size=_bounded_int(
                    request.GET.get("size"), default=10, lowest=1, highest=100
                ),
            )
            sandbox.run(index)
        fields = index.get_fields()
        context = self._context(
            request,
            f"Search index {name}",
            index_name=name,
            description=index._meta.description,
            fields=field_rows(index),
            backends=[backend_status(index, alias) for alias in aliases],
            jobs=IndexJob.objects.filter(index_name=name)[:10],
            actions=IndexJob.Action.choices,
            sandbox=sandbox,
            sandbox_backends=list(backends),
            facetable=[n for n, f in fields.items() if f.facetable],
            sortable=[n for n, f in fields.items() if f.sortable],
            run_url=reverse("admin:django_sift_searchindex_run", args=[name]),
        )
        return TemplateResponse(
            request, "admin/django_sift/searchindex/detail.html", context
        )

    def run_view(self, request: HttpRequest, name: str) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        index = self._index(request, name)
        if not has_perm(request, RUN_PERMISSION):
            raise PermissionDenied
        action = request.POST.get("action", "")
        backend = request.POST.get("backend", "")
        if action not in IndexJob.Action.values or backend not in index._meta.backends:
            messages.error(request, "Unknown action or backend.")
        else:
            job = start_job(index, backend, action, user=request.user)
            level = (
                messages.ERROR
                if job.status == IndexJob.Status.FAILED
                else messages.SUCCESS
            )
            messages.add_message(
                request,
                level,
                f"{job}: {job.get_status_display().lower()}"
                + (f", {job.documents} documents." if job.documents else ".")
                + (f" {job.error}" if job.error else ""),
            )
        return HttpResponseRedirect(
            reverse("admin:django_sift_searchindex_detail", args=[name])
        )


@admin.register(IndexJob)
class IndexJobAdmin(admin.ModelAdmin):
    list_display = [
        "index_name",
        "backend",
        "action",
        "status",
        "documents",
        "created_at",
        "duration",
        "requested_by",
    ]
    list_filter = ["status", "action", "index_name", "backend"]
    search_fields = ["index_name", "error"]
    readonly_fields = [field.name for field in IndexJob._meta.fields]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description="Duration (s)")
    def duration(self, job: IndexJob) -> str:
        return f"{job.duration:.1f}" if job.duration is not None else "—"
