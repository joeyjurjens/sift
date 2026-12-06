"""An index's overview: its health on each backend, what's waiting for a
rebuild, what each engine can do, and what happened lately."""

from typing import Any

from django.http import HttpRequest, HttpResponse

from django_sift import managed_forms
from django_sift.console import access
from django_sift.console.base import IndexPage
from django_sift.models import IndexJob
from sift.backends.base.features import Feature, Support
from sift.backends.base.handler import backends

GROUPS = {
    "text": "Text search",
    "facets": "Facets",
    "filters": "Filters",
    "sorting": "Sorting",
    "ranking": "Ranking",
    "results": "Results",
    "highlight": "Highlighting",
    "vectors": "Vectors",
    "pagination": "Paging",
    "cursor": "Paging",
    "indexing": "Indexing",
}


def capabilities(alias: str) -> list[dict[str, Any]]:
    """What a backend can do, grouped for people: each feature, and whether
    the engine does it or sift does it for the engine."""
    features = backends[alias].features
    grouped: dict[str, list[dict[str, str]]] = {}
    for feature in Feature:
        support = features.support(feature)
        if support is None:
            continue
        group, _, name = feature.value.rpartition(".")
        label = GROUPS.get(group or name, (group or name).capitalize())
        grouped.setdefault(label, []).append(
            {
                "name": (name if group else feature.value).replace("_", " "),
                "emulated": "yes" if support == Support.EMULATED else "",
            }
        )
    return [{"group": group, "features": items} for group, items in grouped.items()]


def engine_of(alias: str) -> str:
    try:
        return type(backends[alias]).__name__.removesuffix("Backend")
    except Exception:  # noqa: BLE001 - a backend that can't start says so elsewhere
        return ""


class Overview(IndexPage):
    tab = "overview"
    template_name = "sift/console/overview.html"
    counts_documents = True

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        statuses = context["backends"]
        cards = []
        for status in statuses:
            cards.append(
                {
                    "status": status,
                    "engine": engine_of(status.alias),
                    "capabilities": [] if status.error else capabilities(status.alias),
                }
            )
        fields = self.index.get_fields()
        context.update(partitions=self._partitions())
        context.update(
            cards=cards,
            documents=max((s.documents or 0 for s in statuses), default=0),
            field_count=sum(1 for f in fields.values() if not f.grouped_from),
            form_count=len(managed_forms.forms_for(self.index)),
            jobs=IndexJob.objects.filter(index_name=name).select_related(
                "requested_by"
            )[:8],
            actions=[
                ("setup", "Set up", "Create the index's storage, if it's missing."),
                ("update", "Update", "Re-index every document in place."),
                (
                    "rebuild",
                    "Rebuild",
                    "Replace every document, swapped in at once where the engine can; applies changes waiting for a rebuild.",
                ),
            ],
            can_run=access.has_perm(request, access.RUN),
            links={
                "search": self.host.url("search", name),
                "fields": self.host.url("fields", name),
                "forms": self.host.url("forms", name),
            },
        )
        return self.respond(request, context)

    def _partitions(self) -> dict[str, Any] | None:
        """For an index stored as several (``sift.schema.partitions``): each
        partition's documents per backend, to see and rebuild them one by one."""
        partitions = self.index._meta.partitions
        if partitions is None:
            return None
        rows = []
        for value in partitions.all():
            stored = self.index.in_partition(value)
            counts = []
            for alias in self.index._meta.backends:
                try:
                    total: int | None = (
                        stored.search().using(alias).page(1, size=1).execute().total
                    )
                    error = ""
                except Exception as exc:  # noqa: BLE001 - shown per partition
                    total, error = None, f"{type(exc).__name__}: {exc}"
                counts.append({"alias": alias, "documents": total, "error": error})
            rows.append(
                {
                    "value": value,
                    "stored": stored._meta.name,
                    "default": value == partitions.default,
                    "counts": counts,
                }
            )
        return {
            "language": partitions.language,
            "rows": rows,
            "backends": list(self.index._meta.backends),
        }
