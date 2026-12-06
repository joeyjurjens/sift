"""The console's home: every search index at a glance, its health on each
backend and what needs attention, and where the rest of search lives."""

from typing import Any, ClassVar

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View

from django_sift import managed_forms
from django_sift.console import access
from django_sift.console.base import GLOBAL_NAV
from django_sift.console.hosts import Host
from django_sift.console.status import backend_status
from django_sift.models import IndexJob, PendingChange
from sift.registry import registry

ELSEWHERE = (
    ("searchquery", gettext_lazy("Recorded searches")),
    ("indexjob", gettext_lazy("Indexing jobs")),
    ("pendingchange", gettext_lazy("Changes waiting to sync")),
)
"""Search settings still kept as admin lists, until the console has a
section for them: model name and label."""
SECTION_PERMISSIONS = {"analyzers": ("django_sift.view_analyzer",)}
"""What a console section needs beyond viewing the console."""


def _source(index: Any) -> str:
    get_model = getattr(index, "get_model", None)
    return get_model()._meta.label if callable(get_model) else ""


class Home(View):
    host: Host = None  # ty: ignore[invalid-assignment] - given to as_view()
    template_name: ClassVar[str] = "sift/console/home.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        assert self.host is not None, "give the page a host: as_view(host=...)"
        if not access.has_perm(request, access.VIEW):
            raise PermissionDenied
        indexes = []
        for index in sorted(registry, key=lambda found: found._meta.name):
            name = index._meta.name
            statuses = [backend_status(index, alias) for alias in index._meta.backends]
            failing = PendingChange.objects.filter(
                index_name=name, attempts__gt=0
            ).count()
            indexes.append(
                {
                    "name": name,
                    "description": index._meta.description,
                    "source": _source(index),
                    "backends": statuses,
                    "fields": len(index.get_fields()),
                    "pages": len(managed_forms.forms_for(index)),
                    "waiting": sum(len(status.pending) for status in statuses),
                    "unsynced": PendingChange.objects.filter(index_name=name).count(),
                    "failing": failing,
                    "last_job": IndexJob.objects.filter(index_name=name).first(),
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
