"""The console's pages as URL patterns, for whatever hosts it: the Django
admin (``django_sift.admin``), Wagtail's admin (django-sift-wagtail), or a
project's own. ``console_urls(host, name)`` gives every page, each view
wrapped by the host (its login and access checks) and named by ``name``
(the host's ``url_name`` without its namespace)."""

import json
from collections.abc import Callable

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.urls import URLPattern, path

from django_sift import configuration
from django_sift.configuration import changes
from django_sift.console import access
from django_sift.console.analyzers import AnalyzerPage, Analyzers, AnalyzerTry
from django_sift.console.base import IndexPage
from django_sift.console.editors import buckets as bucket_editor
from django_sift.console.editors import value_groups
from django_sift.console.fields import (
    AddFieldPage,
    FieldList,
    FieldLooksPreview,
    FieldPage,
    FieldVariantsPreview,
)
from django_sift.console.home import Home
from django_sift.console.hosts import Host
from django_sift.console.insights import Insights
from django_sift.console.merchandising import (
    CurationFind,
    CurationPage,
    CurationPreview,
    Merchandising,
)
from django_sift.console.overview import Overview
from django_sift.console.preview import Curate, Preview
from django_sift.console.relevance import ProfilePage, ProfilePreview, Relevance
from django_sift.console.search_pages import (
    SearchPageBuilder,
    SearchPagePreview,
    SearchPages,
)
from django_sift.indexing.jobs import start_job
from django_sift.models import IndexJob
from sift.exceptions import ConfigurationError, FieldError, SiftError


class BucketsPreview(IndexPage):
    """The bucket editor's live preview and suggestions, as JSON."""

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        """The bucket editor's live preview (``?field=&buckets=[...]``) and
        suggestions (``&suggest=1``), as JSON."""
        index = self.index
        field_name = request.GET.get("field", "")
        declared = index.get_fields().get(field_name)
        if declared is None or not configuration.can_have_buckets(declared):
            return JsonResponse({"error": "Not a number or date field."}, status=400)
        aliases = list(index._meta.backends)
        backend = request.GET.get("backend") or aliases[0]
        if backend not in aliases:
            return JsonResponse({"error": f"{name} isn't on {backend}."}, status=400)
        if not declared.facetable:
            return JsonResponse(
                {
                    "error": f"{field_name} isn't a facet yet, and buckets count "
                    "facet values: set Facet to Yes and save, then the counts "
                    "show here.",
                    "needs_facet": True,
                },
                status=409,
            )
        try:
            if request.GET.get("suggest"):
                return JsonResponse(
                    {"buckets": bucket_editor.suggest(index, field_name, backend)}
                )
            raw = json.loads(request.GET.get("buckets") or "[]")
            checked = changes.checked_buckets(declared, raw)
            return JsonResponse(
                bucket_editor.preview(index, field_name, checked, backend)
            )
        except (
            ValueError,
            TypeError,
            ConfigurationError,
            FieldError,
        ) as exc:  # bad input, said in the editor
            return JsonResponse({"error": str(exc)}, status=400)
        except SiftError as exc:  # the engine: shown, the editor still works
            return JsonResponse({"error": f"{type(exc).__name__}: {exc}"}, status=502)


class GroupsPreview(IndexPage):
    """The value-group editor's preview and suggestions, as JSON."""

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        """The value-group editor's preview (``?field=&groups=[...]``) and
        suggestions (``&suggest=1``), as JSON."""
        index = self.index
        field_name = request.GET.get("field", "")
        declared = index.get_fields().get(field_name)
        if declared is None or not changes.can_have_groups(declared):
            return JsonResponse({"error": "Not a keyword field."}, status=400)
        aliases = list(index._meta.backends)
        backend = request.GET.get("backend") or aliases[0]
        if backend not in aliases:
            return JsonResponse({"error": f"{name} isn't on {backend}."}, status=400)
        try:
            if request.GET.get("suggest"):
                return JsonResponse(
                    {"groups": value_groups.suggest(index, field_name, backend)}
                )
            raw = json.loads(request.GET.get("groups") or "[]")
            checked = changes.checked_groups(index, declared, raw)
            return JsonResponse(
                value_groups.preview(index, field_name, checked, backend)
            )
        except (ValueError, TypeError, ConfigurationError, FieldError) as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except SiftError as exc:
            return JsonResponse({"error": f"{type(exc).__name__}: {exc}"}, status=502)


class RunJob(IndexPage):
    """Start an index job (set up, update, rebuild), then back to the page."""

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self.index
        if not access.has_perm(request, access.RUN):
            raise PermissionDenied
        action = request.POST.get("action", "")
        backend = request.POST.get("backend", "")
        partition = request.POST.get("partition", "")
        partitions = index._meta.partitions
        if (
            action not in IndexJob.Action.values
            or backend not in index._meta.backends
            or (partition and (partitions is None or partition not in partitions.all()))
        ):
            messages.error(request, "Unknown action, backend or partition.")
        else:
            job = start_job(
                index, backend, action, user=request.user, partition=partition
            )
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
        back = request.POST.get("next", "")
        if not back.startswith(self.host.url("detail", name)):
            back = self.host.url("detail", name)
        return HttpResponseRedirect(back)


def console_urls(host: Host, name: Callable[[str], str]) -> list[URLPattern]:
    return [
        path(
            "",
            host.wrap(Home.as_view(host=host)),
            name=name("changelist"),
        ),
        # Before the index pages: "analyzers" is a section, not an index.
        path(
            "analyzers/",
            host.wrap(Analyzers.as_view(host=host)),
            name=name("analyzers"),
        ),
        path(
            "analyzers/new/",
            host.wrap(AnalyzerPage.as_view(host=host)),
            name=name("analyzer_new"),
        ),
        path(
            "analyzers/try/",
            host.wrap(AnalyzerTry.as_view(host=host)),
            name=name("analyzer_try"),
        ),
        path(
            "analyzers/<slug:name>/",
            host.wrap(AnalyzerPage.as_view(host=host)),
            name=name("analyzer"),
        ),
        path(
            "<str:name>/",
            host.wrap(Overview.as_view(host=host)),
            name=name("detail"),
        ),
        path(
            "<str:name>/fields/",
            host.wrap(FieldList.as_view(host=host)),
            name=name("fields"),
        ),
        path(
            "<str:name>/fields/<str:field>/",
            host.wrap(FieldPage.as_view(host=host)),
            name=name("field"),
        ),
        path(
            "<str:name>/fields/<str:field>/variants/",
            host.wrap(FieldVariantsPreview.as_view(host=host)),
            name=name("field_variants"),
        ),
        path(
            "<str:name>/fields/<str:field>/looks/",
            host.wrap(FieldLooksPreview.as_view(host=host)),
            name=name("field_looks"),
        ),
        path(
            "<str:name>/add-field/",
            host.wrap(AddFieldPage.as_view(host=host)),
            name=name("add_field"),
        ),
        path(
            "<str:name>/forms/",
            host.wrap(SearchPages.as_view(host=host)),
            name=name("forms"),
        ),
        path(
            "<str:name>/forms/<str:key>/",
            host.wrap(SearchPageBuilder.as_view(host=host)),
            name=name("form"),
        ),
        path(
            "<str:name>/forms/<str:key>/preview/",
            host.wrap(SearchPagePreview.as_view(host=host)),
            name=name("form_preview"),
        ),
        path(
            "<str:name>/api/groups/",
            host.wrap(GroupsPreview.as_view(host=host)),
            name=name("groups"),
        ),
        path(
            "<str:name>/api/buckets/",
            host.wrap(BucketsPreview.as_view(host=host)),
            name=name("buckets"),
        ),
        path(
            "<str:name>/search/",
            host.wrap(Preview.as_view(host=host)),
            name=name("search"),
        ),
        path(
            "<str:name>/preview/curate/",
            host.wrap(Curate.as_view(host=host)),
            name=name("curate"),
        ),
        path(
            "<str:name>/relevance/",
            host.wrap(Relevance.as_view(host=host)),
            name=name("relevance"),
        ),
        path(
            "<str:name>/relevance/profiles/new/",
            host.wrap(ProfilePage.as_view(host=host)),
            name=name("profile_new"),
        ),
        path(
            "<str:name>/relevance/profiles/preview/",
            host.wrap(ProfilePreview.as_view(host=host)),
            name=name("profile_preview"),
        ),
        path(
            "<str:name>/relevance/profiles/<slug:key>/",
            host.wrap(ProfilePage.as_view(host=host)),
            name=name("profile"),
        ),
        path(
            "<str:name>/merchandising/",
            host.wrap(Merchandising.as_view(host=host)),
            name=name("merchandising"),
        ),
        path(
            "<str:name>/merchandising/new/",
            host.wrap(CurationPage.as_view(host=host)),
            name=name("curation_new"),
        ),
        path(
            "<str:name>/merchandising/<int:pk>/",
            host.wrap(CurationPage.as_view(host=host)),
            name=name("curation"),
        ),
        path(
            "<str:name>/merchandising/preview/",
            host.wrap(CurationPreview.as_view(host=host)),
            name=name("curation_preview"),
        ),
        path(
            "<str:name>/merchandising/find/",
            host.wrap(CurationFind.as_view(host=host)),
            name=name("curation_find"),
        ),
        path(
            "<str:name>/insights/",
            host.wrap(Insights.as_view(host=host)),
            name=name("insights"),
        ),
        path(
            "<str:name>/run/",
            host.wrap(RunJob.as_view(host=host)),
            name=name("run"),
        ),
    ]
