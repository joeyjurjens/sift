"""The console's home: every search index at a glance, its health on each
backend and what needs attention, and where the rest of search lives."""

from typing import Any

from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift.configuration import drift
from django_sift.console import access, glossary, languages
from django_sift.console.base import ConsoleBase, index_title
from django_sift.console.capabilities import stored_in
from django_sift.console.status import backend_statuses
from django_sift.forms.managed import forms_for
from django_sift.models import IndexJob, PendingChange
from python_sift.registry import registry

ELSEWHERE = (
    ("django_sift_analytics", "searchqueryday", gettext_lazy("Recorded searches")),
    ("django_sift", "suggestedsearch", gettext_lazy("Suggested searches")),
    ("django_sift", "indexjob", gettext_lazy("Rebuilds and refreshes")),
    ("django_sift", "pendingchange", gettext_lazy("Changed items on their way")),
)
"""Search settings still kept as admin lists, until the console has a
section for them: app label, model name and label. Linked where the host
has the list and the app is installed."""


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


class Home(ConsoleBase):
    template_name = "sift/console/home.html"

    def get(self, request: HttpRequest) -> HttpResponse:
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
                    "title": index_title(index),
                    "description": index._meta.description,
                    "source": _source(index),
                    "languages": languages.of_index(index),
                    "storages": [
                        {
                            "status": status,
                            "label": stored_in(status.alias),
                            "items": max(status.parts.values(), default=0)
                            if status.parts
                            else status.documents,
                        }
                        for status in statuses
                    ],
                    "fields": len(index.get_fields()),
                    "pages": len(forms_for(index)),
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
            **self.frame_context(
                request,
                _("Search"),
                [{"label": str(glossary.SEARCH_INDEXES), "url": ""}],
            ),
            "indexes": indexes,
            "elsewhere": self._elsewhere(request),
        }
        return self.respond(request, context)

    def _elsewhere(self, request: HttpRequest) -> list[dict[str, Any]]:
        links = []
        for app_label, model, label in ELSEWHERE:
            if not access.has_perm(request, f"{app_label}.view_{model}"):
                continue
            url = self.host.changelist(app_label, model)
            if url:
                links.append({"label": label, "url": url})
        return links
