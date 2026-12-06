"""The console's home: every search index at a glance, its health on each
backend and what needs attention, and where the rest of search lives."""

from typing import Any, ClassVar

from django.core.exceptions import PermissionDenied
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View

from django_sift import managed_forms
from django_sift.configuration import drift
from django_sift.console import access
from django_sift.console.base import GLOBAL_NAV
from django_sift.console.hosts import Host
from django_sift.console.status import backend_statuses
from django_sift.models import IndexJob, PendingChange
from sift.registry import registry

ELSEWHERE = (
    ("searchquery", gettext_lazy("Recorded searches")),
    ("indexjob", gettext_lazy("Indexing jobs")),
    ("pendingchange", gettext_lazy("Changes waiting to sync")),
)
"""Search settings still kept as admin lists, until the console has a
section for them: model name and label."""
SECTION_PERMISSIONS = {"analyzers": access.VIEW_ANALYZERS}
"""What a console section needs beyond viewing the console."""


def _source(index: Any) -> str:
    get_model = getattr(index, "get_model", None)
    return get_model()._meta.label if callable(get_model) else ""


def _waiting(names: list[str]) -> dict[str, tuple[int, int]]:
    """Per index: changes waiting to sync, and how many of them failed."""
    rows = (
        PendingChange.objects.filter(index_name__in=names)
        .values("index_name")
        .annotate(total=Count("pk"), failing=Count("pk", filter=Q(attempts__gt=0)))
        .order_by()
    )
    return {row["index_name"]: (row["total"], row["failing"]) for row in rows}


def _last_jobs(names: list[str]) -> dict[str, IndexJob]:
    latest = (
        IndexJob.objects.filter(index_name=OuterRef("index_name"))
        .order_by("-created_at", "-pk")
        .values("pk")[:1]
    )
    jobs = IndexJob.objects.filter(index_name__in=names, pk=Subquery(latest))
    return {job.index_name: job for job in jobs}


class Home(View):
    host: Host = None  # ty: ignore[invalid-assignment] - given to as_view()
    template_name: ClassVar[str] = "sift/console/home.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        assert self.host is not None, "give the page a host: as_view(host=...)"
        if not access.has_perm(request, access.VIEW):
            raise PermissionDenied
        found = sorted(registry, key=lambda index: index._meta.name)
        names = [index._meta.name for index in found]
        applied = drift.applied_signatures(names)
        waiting = _waiting(names)
        last_jobs = _last_jobs(names)
        indexes = []
        for index in found:
            name = index._meta.name
            statuses = backend_statuses(index, documents=True, applied=applied)
            unsynced, failing = waiting.get(name, (0, 0))
            indexes.append(
                {
                    "name": name,
                    "description": index._meta.description,
                    "source": _source(index),
                    "backends": statuses,
                    "fields": len(index.get_fields()),
                    "pages": len(managed_forms.forms_for(index)),
                    "waiting": sum(len(status.pending) for status in statuses),
                    "unsynced": unsynced,
                    "failing": failing,
                    "last_job": last_jobs.get(name),
                    "attention": failing
                    or any(status.error or status.pending for status in statuses),
                    "url": self.host.url("detail", name),
                    "links": {
                        "fields": self.host.url("fields", name),
                        "forms": self.host.url("forms", name),
                        "search": self.host.url("search", name),
                    },
                }
            )
        context = {
            **self.host.context(request),
            "console_frame": self.host.frame,
            "title": _("Search"),
            "crumbs": [{"label": _("Search indexes"), "url": ""}],
            "indexes": indexes,
            "indexes_url": self.host.url("changelist"),
            "elsewhere": self._elsewhere(request),
            "sections": [
                {"key": key, "label": label, "url": self.host.url(page)}
                for key, page, label in GLOBAL_NAV
                if access.has_perm(request, *SECTION_PERMISSIONS.get(key, ()))
            ],
        }
        return TemplateResponse(request, self.template_name, context)

    def _elsewhere(self, request: HttpRequest) -> list[dict[str, Any]]:
        links = []
        for model, label in ELSEWHERE:
            if not access.has_perm(request, f"django_sift.view_{model}"):
                continue
            try:
                url = reverse(f"admin:django_sift_{model}_changelist")
            except NoReverseMatch:
                continue
            links.append({"label": label, "url": url})
        return links
