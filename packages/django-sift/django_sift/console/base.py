"""What console pages share: access checks, the frame, and for the pages of
an index, finding it and its header, navigation and "apply changes" banner."""

from typing import Any, ClassVar

from django.apps import apps
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.views import View

from django_sift.configuration import drift
from django_sift.console import access, capabilities, glossary, languages
from django_sift.console.capabilities import Capabilities
from django_sift.console.hosts import Host
from django_sift.console.status import backend_statuses
from python_sift.registry import registry
from python_sift.schema.index import Index

NAV = (
    ("overview", "detail", glossary.OVERVIEW),
    ("search", "search", glossary.TRY_A_SEARCH),
    ("fields", "fields", glossary.FIELDS),
    ("forms", "forms", glossary.SEARCH_PAGES),
    ("relevance", "relevance", glossary.RANKING),
    ("ranking_rules", "ranking_rules", glossary.MOVED),
    ("merchandising", "merchandising", glossary.PINNED),
    ("insights", "insights", glossary.INSIGHTS),
)
"""The sections of an index: key, URL name and label, in sidebar order."""
ANALYTICS = "django_sift.contrib.analytics"
"""The app whose recorded searches Insights shows."""


def index_title(index: type[Index]) -> str:
    """What people call an index: its model's plural ("Products"), else
    its name. The name stays beside it, small, for whoever wrote the code."""
    model = getattr(index._meta, "model", None)
    if model is not None:
        plural = str(model._meta.verbose_name_plural)
        return plural[:1].upper() + plural[1:]
    return index._meta.name


def index_sections(can: Capabilities) -> list[tuple[str, str, str]]:
    """``NAV``, with Insights only when analytics is installed, and only
    the sections the index's backends can do."""
    with_insights = apps.is_installed(ANALYTICS)
    return [
        (key, page, str(label))
        for key, page, label in NAV
        if (with_insights or key != "insights") and can.section(key)
    ]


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
    can = capabilities.of_index(index)
    statuses = backend_statuses(index, documents=documents)
    pending = [
        {
            "backend": status.alias,
            "label": capabilities.stored_in(status.alias),
            "changes": status.pending_words,
        }
        for status in statuses
        if status.pending
    ]
    return {
        "pending": pending,
        "pending_count": sum(len(item["changes"]) for item in pending),
        "index": index,
        "index_name": name,
        "index_title": index_title(index),
        "description": index._meta.description,
        "tab": tab,
        "nav": [
            {"key": key, "label": label, "url": host.url(page, name)}
            for key, page, label in index_sections(can)
        ],
        "can": can,
        "with_insights": apps.is_installed(ANALYTICS),
        "backends": statuses,
        "notices": drift.notices(index),
        "run_url": host.url("run", name),
        "can_run": access.has_perm(request, access.RUN),
    }


def pending_fields(context: dict[str, Any]) -> set[str]:
    """Fields with changes a rebuild would apply, on any backend."""
    return {change.field for status in context["backends"] for change in status.pending}


def _partitions(index: type[Index]) -> list[str]:
    """The partitions a console page picks from: none for an index without
    them, or whose partitions follow the language (as visitors' do)."""
    partitions = index._meta.partitions
    if partitions is None or partitions.language:
        return []
    return list(partitions.all())


def _pick(index: type[Index], values: list[str], request: HttpRequest | None) -> str:
    if not values:
        return ""
    wanted = ""
    if request is not None:
        wanted = request.GET.get("sift_partition") or request.POST.get(
            "sift_partition", ""
        )
    default = index._meta.partitions.default if index._meta.partitions else None
    return wanted if wanted in values else (default or values[0])


def chosen_partition(index: type[Index], request: HttpRequest | None) -> str:
    """The partition a console page reads: the one picked
    (``sift_partition``), else the default, else the first; ``""`` where
    there's none to pick."""
    return _pick(index, _partitions(index), request)


def chosen_language(index: type[Index], request: HttpRequest | None) -> str:
    """The language a console page searches in: the one picked
    (``sift_language``), else the index's default; ``""`` for an index of
    one language."""
    found = languages.of_index(index)
    if found is None:
        return ""
    wanted = ""
    if request is not None:
        wanted = request.GET.get("sift_language") or request.POST.get(
            "sift_language", ""
        )
    if found.get(wanted) is not None:
        return wanted
    return next(
        (language.code for language in found.languages if language.default),
        found.languages[0].code if found.languages else "",
    )


def console_search(index: type[Index], request: HttpRequest | None) -> Any:
    """A search the console can run on any index, of the partition and in
    the language the page picked (``chosen_partition``, ``chosen_language``)."""
    search = index.search()
    partition = chosen_partition(index, request)
    if partition:
        search = search.partition(partition)
    language = chosen_language(index, request)
    return search.language(language) if language else search


def partition_choices(index: type[Index], request: HttpRequest) -> dict[str, Any]:
    """For pages that search: the partitions and languages to pick from,
    and the ones picked."""
    values = _partitions(index)
    found = languages.of_index(index)
    return {
        "partitions": values,
        "partition": _pick(index, values, request),
        "languages": found.languages if found is not None else (),
        "language": chosen_language(index, request),
    }


GLOBAL_NAV = (("analyzers", "analyzers", glossary.WORD_HANDLING),)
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
        if not self.capabilities().section(self.section_key()):
            # Linked from nowhere on these engines, but an old link may lead here.
            messages.info(request, self.unavailable_message())
            return HttpResponseRedirect(self.unavailable_url())
        return super().dispatch(request, *args, **kwargs)

    def prepare(self, **kwargs: Any) -> None:
        """Find what the URL names, once access is granted."""

    def section_key(self) -> str:
        """The sidebar section the page belongs to, for ``capabilities.SECTIONS``."""
        return ""

    def capabilities(self) -> Capabilities:
        """What the engines behind the page can do: every configured one."""
        return capabilities.configured()

    def unavailable_message(self) -> str:
        labels = {key: label for key, _page, label in (*NAV, *GLOBAL_NAV)}
        return _("%(section)s isn't available: %(engines)s doesn't support it.") % {
            "section": labels.get(self.section_key(), self.section_key()),
            "engines": self.capabilities().engine_names,
        }

    def unavailable_url(self) -> str:
        return self.host.url("changelist")

    def frame_context(
        self, request: HttpRequest, title: str, crumbs: list[dict[str, str]]
    ) -> dict[str, Any]:
        configured = capabilities.configured()
        return {
            **self.host.context(request),
            "console_frame": self.host.frame,
            "title": title,
            "crumbs": self.host.crumbs(crumbs),
            "indexes": [
                {
                    "name": index._meta.name,
                    "title": index_title(index),
                    "url": self.host.url("detail", index._meta.name),
                }
                for index in sorted(registry, key=lambda found: found._meta.name)
            ],
            "indexes_url": self.host.url("changelist"),
            "sections": [
                {"key": key, "label": label, "url": self.host.url(page)}
                for key, page, label in GLOBAL_NAV
                if access.has_perm(request, *SECTION_PERMISSIONS.get(key, ()))
                and configured.section(key)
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

    def section_key(self) -> str:
        return self.tab

    def capabilities(self) -> Capabilities:
        return capabilities.of_index(self.index)

    def unavailable_url(self) -> str:
        return self.host.url("detail", self.index._meta.name)

    def context(self, request: HttpRequest) -> dict[str, Any]:
        """The frame's and the index header's context, for ``respond``."""
        name = self.index._meta.name
        labels = {key: str(label) for key, _, label in NAV}
        crumbs = [
            {"label": str(glossary.SEARCH_INDEXES), "url": self.host.url("changelist")},
            {
                "label": index_title(self.index),
                "url": self.host.url("detail", name) if self.tab != "overview" else "",
            },
        ]
        if self.tab != "overview":
            crumbs.append({"label": labels.get(self.tab, self.tab), "url": ""})
        return {
            **self.frame_context(request, index_title(self.index), crumbs),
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

    def section_key(self) -> str:
        return self.section

    def context(self, request: HttpRequest, title: str) -> dict[str, Any]:
        labels = {key: str(label) for key, _, label in GLOBAL_NAV}
        crumbs = [
            {"label": str(glossary.SEARCH_INDEXES), "url": self.host.url("changelist")},
            {"label": labels.get(self.section, title), "url": ""},
        ]
        return {
            **self.frame_context(request, title, crumbs),
            "section": self.section,
        }
