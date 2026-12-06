"""What every console page of an index shares: finding the index, checking
access, and the header, navigation and "apply changes" banner."""

from typing import Any, ClassVar

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest
from django.template.response import TemplateResponse
from django.views import View

from django_sift import configuration
from django_sift.console import access
from django_sift.console.hosts import Host
from django_sift.console.status import backend_statuses
from sift.registry import registry
from sift.schema.index import Index

NAV = (
    ("overview", "detail", "Overview"),
    ("search", "search", "Search preview"),
    ("fields", "fields", "Fields"),
    ("forms", "forms", "Search pages"),
    ("relevance", "relevance", "Relevance"),
    ("merchandising", "merchandising", "Merchandising"),
    ("insights", "insights", "Insights"),
)
"""The sections of an index: key, URL name and label, in sidebar order."""


def find_index(name: str) -> type[Index]:
    if name not in registry:
        raise Http404(f"No search index {name!r}.")
    return registry.get(name)


def index_context(
    request: HttpRequest,
    index: type[Index],
    host: Host,
    tab: str,
    *,
    documents: bool = False,
) -> dict[str, Any]:
    """The header every page of an index shows: navigation, what a rebuild
    would apply on each backend, and where settings drifted from the code.
    Each backend's documents are counted only when asked."""
    name = index._meta.name
    statuses = backend_statuses(index, documents=documents)
    labels = {key: label for key, _, label in NAV}
    crumbs = [
        {"label": "Search indexes", "url": host.url("changelist")},
        {"label": name, "url": host.url("detail", name) if tab != "overview" else ""},
    ]
    if tab != "overview":
        crumbs.append({"label": labels.get(tab, tab), "url": ""})
    pending = [
        {"backend": status.alias, "changes": status.pending}
        for status in statuses
        if status.pending
    ]
    return {
        "crumbs": crumbs,
        "sections": [
            {"key": key, "label": label, "url": host.url(page, name)}
            for key, page, label in NAV
        ],
        "indexes": [
            {"name": other._meta.name, "url": host.url("detail", other._meta.name)}
            for other in sorted(registry, key=lambda found: found._meta.name)
        ],
        "pending": pending,
        "pending_count": sum(len(item["changes"]) for item in pending),
        "console_frame": host.frame,
        "index": index,
        "index_name": name,
        "description": index._meta.description,
        "tab": tab,
        "nav": [
            {"key": key, "label": label, "url": host.url(page, name)}
            for key, page, label in NAV
        ],
        # Kept for the pages not yet moved to the console layout.
        "tabs": {key: host.url(page, name) for key, page, _ in NAV},
        "backends": statuses,
        "pending_any": any(status.pending for status in statuses),
        "notices": configuration.notices(index),
        "run_url": host.url("run", name),
        "indexes_url": host.url("changelist"),
        "can_run": access.has_perm(request, access.RUN),
    }


def pending_fields(context: dict[str, Any]) -> set[str]:
    """Fields with changes a rebuild would apply, on any backend."""
    return {
        change.split(":", 1)[0]
        for status in context["backends"]
        for change in status.pending
    }


class IndexPage(View):
    """A console page of one index. Subclasses set ``tab`` and
    ``template_name`` and add to ``get_context``."""

    host: Host = None  # ty: ignore[invalid-assignment] - given to as_view()
    tab: ClassVar[str] = ""
    template_name: ClassVar[str] = ""
    permissions: ClassVar[tuple[str, ...]] = (access.VIEW,)
    counts_documents: ClassVar[bool] = False
    """Whether the page shows each backend's document count, which takes
    a request per backend and partition."""
    index: type[Index]

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        assert self.host is not None, "give the page a host: as_view(host=...)"
        if not access.has_perm(request, *self.permissions):
            raise PermissionDenied
        self.index = find_index(kwargs["name"])
        return super().dispatch(request, *args, **kwargs)

    def context(self, request: HttpRequest) -> dict[str, Any]:
        """The frame's and the index header's context, for ``respond``."""
        return {
            **self.host.context(request),
            **index_context(
                request,
                self.index,
                self.host,
                self.tab,
                documents=self.counts_documents,
            ),
            "title": self.index._meta.name,
        }

    def respond(
        self, request: HttpRequest, context: dict[str, Any]
    ) -> TemplateResponse:
        return TemplateResponse(request, self.template_name, context)


def console_search(index: type[Index], request: HttpRequest | None = None) -> Any:
    """A search the console can run on any index. A partitioned one
    (``sift.schema.partitions``) reads the partition the page picked
    (``?sift_partition=``), else its default, else its first; language
    partitions follow the language, as visitors' searches do."""
    search = index.search()
    partitions = index._meta.partitions
    if partitions is None or partitions.language:
        return search
    values = partitions.all()
    if not values:
        return search
    wanted = request.GET.get("sift_partition", "") if request is not None else ""
    return search.partition(
        wanted if wanted in values else (partitions.default or values[0])
    )


def partition_choices(index: type[Index], request: HttpRequest) -> dict[str, Any]:
    """For pages that search: the partitions to pick from, and the one picked."""
    partitions = index._meta.partitions
    if partitions is None or partitions.language:
        return {"partitions": [], "partition": ""}
    values = list(partitions.all())
    wanted = request.GET.get("sift_partition", "")
    return {
        "partitions": values,
        "partition": wanted
        if wanted in values
        else (partitions.default or (values[0] if values else "")),
    }


GLOBAL_NAV = (("analyzers", "analyzers", "Analyzers"),)
"""Console sections that aren't about one index: key, URL name and label."""


class ConsolePage(View):
    """A console page about search as a whole rather than one index (its
    analyzers, say): the indexes and these sections in the sidebar."""

    host: Host = None  # ty: ignore[invalid-assignment] - given to as_view()
    section: ClassVar[str] = ""
    template_name: ClassVar[str] = ""
    permissions: ClassVar[tuple[str, ...]] = (access.VIEW,)

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        assert self.host is not None, "give the page a host: as_view(host=...)"
        if not access.has_perm(request, *self.permissions):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def context(self, request: HttpRequest, title: str) -> dict[str, Any]:
        labels = {key: label for key, _, label in GLOBAL_NAV}
        return {
            **self.host.context(request),
            "console_frame": self.host.frame,
            "title": title,
            "crumbs": [
                {"label": "Search indexes", "url": self.host.url("changelist")},
                {"label": labels.get(self.section, title), "url": ""},
            ],
            "indexes": [
                {
                    "name": index._meta.name,
                    "url": self.host.url("detail", index._meta.name),
                }
                for index in sorted(registry, key=lambda found: found._meta.name)
            ],
            "sections": [
                {"key": key, "label": label, "url": self.host.url(page)}
                for key, page, label in GLOBAL_NAV
            ],
            "section": self.section,
            "indexes_url": self.host.url("changelist"),
        }

    def respond(
        self, request: HttpRequest, context: dict[str, Any]
    ) -> TemplateResponse:
        return TemplateResponse(request, self.template_name, context)
