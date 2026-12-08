"""An index's overview: its items and where they're stored, its languages
(or other parts), what's waiting for a rebuild, what each engine can do,
and what happened lately."""

from dataclasses import dataclass, field
from typing import Any

from django.http import HttpRequest, HttpResponse

from django_sift.console import access, glossary
from django_sift.console import languages as index_languages
from django_sift.console.base import IndexPage
from django_sift.console.capabilities import engine_name, stored_in
from django_sift.console.status import BackendStatus
from django_sift.forms.managed import forms_for
from django_sift.indexing.jobs import runs_in_background
from django_sift.models import IndexJob
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.schema.index import Index

GROUPS = {
    "text": "Text search",
    "filter": "Filters",
    "sort": "Sorting",
    "ranking": "Ranking",
    "facet": "Filter lists",
    "results": "Results",
    "pagination": "Paging",
    "indexing": "Keeping items up to date",
    "vector": "Searching by meaning",
    "request": "Requests",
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
        group, _, name = feature.value.partition(".")
        grouped.setdefault(GROUPS[group], []).append(
            {
                "name": name.replace("_", " "),
                "emulated": "yes" if support == Support.EMULATED else "",
            }
        )
    return [{"group": group, "features": items} for group, items in grouped.items()]


@dataclass
class Part:
    """One part of an index stored in parts: a language, or another value."""

    value: str
    label: str
    default: bool
    documents: int | None = None


@dataclass
class Storage:
    """One backend an index is stored in, as the overview shows it."""

    status: BackendStatus
    label: str
    engine: str
    parts: list[Part] = field(default_factory=list)
    capabilities: list[dict[str, Any]] = field(default_factory=list)


class Overview(IndexPage):
    tab = "overview"
    template_name = "sift/console/overview.html"
    counts_documents = True

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        statuses: list[BackendStatus] = context["backends"]
        languages = index_languages.of_index(self.index)
        storages = [
            Storage(
                status,
                stored_in(status.alias),
                engine_name(status.alias),
                parts=_parts(self.index, status, languages),
                capabilities=[] if status.error else capabilities(status.alias),
            )
            for status in statuses
        ]
        per_part = [
            part.documents or 0 for storage in storages for part in storage.parts
        ]
        fields = self.index.get_fields()
        partitions = self.index._meta.partitions
        context.update(
            storages=storages,
            several_storages=len(storages) > 1,
            languages=languages,
            parts=partitions is not None and not partitions.language,
            documents=max(per_part or [s.documents or 0 for s in statuses], default=0),
            field_count=sum(1 for f in fields.values() if not f.grouped_from),
            form_count=len(forms_for(self.index)),
            jobs=_jobs(name, languages),
            actions=[
                ("rebuild", *glossary.JOBS["rebuild"]),
                ("update", *glossary.JOBS["update"]),
            ],
            more_actions=[("setup", *glossary.JOBS["setup"])],
            clear=glossary.JOBS["clear"],
            can_run=access.has_perm(request, access.RUN),
            in_background=runs_in_background(),
            links={
                "search": self.host.url("search", name),
                "fields": self.host.url("fields", name),
                "forms": self.host.url("forms", name),
            },
        )
        return self.respond(request, context)


def _parts(
    index: type[Index],
    status: BackendStatus,
    languages: index_languages.IndexLanguages | None,
) -> list[Part]:
    """For an index stored in parts (``python_sift.schema.partitions``):
    each part's items in one storage (as counted for the page), to see and
    rebuild them one by one."""
    partitions = index._meta.partitions
    if partitions is None:
        return []
    parts = []
    for value in partitions.all():
        language = languages.get(value) if languages is not None else None
        parts.append(
            Part(
                value,
                language.name if language is not None else value,
                value == partitions.default
                or (language is not None and language.default),
                status.parts.get(value),
            )
        )
    return parts


def _jobs(
    name: str, languages: index_languages.IndexLanguages | None
) -> list[dict[str, Any]]:
    """The latest jobs, each with its part's name: "Dutch" for "nl"."""
    jobs = IndexJob.objects.filter(index_name=name).select_related("requested_by")[:8]
    return [
        {
            "job": job,
            "part": (
                found.name
                if languages is not None
                and job.partition
                and (found := languages.get(job.partition)) is not None
                else job.partition
            ),
        }
        for job in jobs
    ]
