"""What console pages share: access checks, the frame, and for the pages of
an index, finding it and its header, navigation and "apply changes" banner."""

from typing import Any, ClassVar

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest
from django.template.response import TemplateResponse
from django.views import View

from django_sift.configuration import drift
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


def index_header(
    request: HttpRequest,
    index: type[Index],
    host: Host,
    tab: str,
    *,
    documents: bool = False,
) -> dict[str, Any]:
    """The header every page of an index shows: its sections, what a
    rebuild would apply on each backend, and where settings drifted from
    the code. Each backend's documents are counted only when asked."""
    name = index._meta.name
    statuses = backend_statuses(index, documents=documents)
    pending = [
        {"backend": status.alias, "changes": status.pending}
        for status in statuses
        if status.pending
    ]
    return {
        "pending": pending,
        "pending_count": sum(len(item["changes"]) for item in pending),
        "index": index,
        "index_name": name,
        "description": index._meta.description,
        "tab": tab,
        "nav": [
            {"key": key, "label": label, "url": host.url(page, name)}
            for key, page, label in NAV
        ],
        "backends": statuses,
        "notices": drift.notices(index),
        "run_url": host.url("run", name),
        "can_run": access.has_perm(request, access.RUN),
    }


def pending_fields(context: dict[str, Any]) -> set[str]:
    """Fields with changes a rebuild would apply, on any backend."""
    return {
        change.split(":", 1)[0]
        for status in context["backends"]
        for change in status.pending
    }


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
SECTION_PERMISSIONS = {"analyzers": access.VIEW_ANALYZERS}
"""What a console section needs beyond viewing the console."""


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class ConsoleBase(View):
    """A console page: access checks and the frame around it (breadcrumbs,
    the index switcher, the search settings sections)."""

    host: Host = None  # ty: ignore[invalid-assignment] - given to as_view()
    template_name: ClassVar[str] = ""
    permissions: ClassVar[tuple[str, ...]] = (access.VIEW,)
    """What any request to the page needs."""
    edit_permissions: ClassVar[tuple[str, ...]] = ()
    """What a request that changes something (any but GET, HEAD and
    OPTIONS) needs as well. Pages that post only to preview leave it empty."""

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        assert self.host is not None, "give the page a host: as_view(host=...)"
        needed = self.permissions
        if request.method not in SAFE_METHODS:
            needed = (*needed, *self.edit_permissions)
        if not access.has_perm(request, *needed):
            raise PermissionDenied
        self.prepare(**kwargs)
        return super().dispatch(request, *args, **kwargs)

    def prepare(self, **kwargs: Any) -> None:
        """Find what the URL names, once access is granted."""

    def frame_context(
        self, request: HttpRequest, title: str, crumbs: list[dict[str, str]]
    ) -> dict[str, Any]:
        return {
            **self.host.context(request),
            "console_frame": self.host.frame,
            "title": title,
            "crumbs": crumbs,
            "indexes": [
                {
                    "name": index._meta.name,
                    "url": self.host.url("detail", index._meta.name),
                }
                for index in sorted(registry, key=lambda found: found._meta.name)
            ],
            "indexes_url": self.host.url("changelist"),
            "sections": [
                {"key": key, "label": label, "url": self.host.url(page)}
                for key, page, label in GLOBAL_NAV
                if access.has_perm(request, *SECTION_PERMISSIONS.get(key, ()))
            ],
        }

    def respond(
        self, request: HttpRequest, context: dict[str, Any]
    ) -> TemplateResponse:
        return TemplateResponse(request, self.template_name, context)


class IndexPage(ConsoleBase):
    """A console page of one index. Subclasses set ``tab`` and
    ``template_name`` and add to ``context``."""

    tab: ClassVar[str] = ""
    counts_documents: ClassVar[bool] = False
    """Whether the page shows each backend's document count, which takes
    a request per backend and partition."""
    index: type[Index]

    def prepare(self, **kwargs: Any) -> None:
        self.index = find_index(kwargs["name"])

    def context(self, request: HttpRequest) -> dict[str, Any]:
        """The frame's and the index header's context, for ``respond``."""
        name = self.index._meta.name
        labels = {key: label for key, _, label in NAV}
        crumbs = [
            {"label": "Search indexes", "url": self.host.url("changelist")},
            {
                "label": name,
                "url": self.host.url("detail", name) if self.tab != "overview" else "",
            },
        ]
        if self.tab != "overview":
            crumbs.append({"label": labels.get(self.tab, self.tab), "url": ""})
        return {
            **self.frame_context(request, name, crumbs),
            **index_header(
                request,
                self.index,
                self.host,
                self.tab,
                documents=self.counts_documents,
            ),
        }


class ConsolePage(ConsoleBase):
    """A console page about search as a whole rather than one index (its
    analyzers, say): the indexes and these sections in the sidebar."""

    section: ClassVar[str] = ""

    def context(self, request: HttpRequest, title: str) -> dict[str, Any]:
        labels = {key: label for key, _, label in GLOBAL_NAV}
        crumbs = [
            {"label": "Search indexes", "url": self.host.url("changelist")},
            {"label": labels.get(self.section, title), "url": ""},
        ]
        return {
            **self.frame_context(request, title, crumbs),
            "section": self.section,
        }
