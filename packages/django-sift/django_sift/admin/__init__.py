"""Admin pages for search: index overview and detail, a search sandbox, job history.

Indexes live in code, so "Search indexes" is backed by the registry and the
backends rather than a table. Viewing needs ``django_sift.view_indexjob``;
running jobs needs ``django_sift.add_indexjob``; the search sandbox, which
shows every stored field, needs ``django_sift.use_sandbox``.
"""

import json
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
    JsonResponse,
)
from django.urls import URLPattern, path, reverse

from django_sift import changes, configuration
from django_sift.admin import analyzers as analyzers_admin  # noqa: F401 - registers
from django_sift.admin import buckets as bucket_editor
from django_sift.admin import fields as fields_admin  # noqa: F401 - registers
from django_sift.admin import rewrites as rewrites
from django_sift.admin import value_groups
from django_sift.console.analyzers import AnalyzerPage, Analyzers, AnalyzerTry
from django_sift.console.fields import (
    AddFieldPage,
    FieldList,
    FieldLooksPreview,
    FieldPage,
    FieldVariantsPreview,
)
from django_sift.console.home import Home
from django_sift.console.hosts import Host, admin_host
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
from django_sift.jobs import start_job
from django_sift.models import IndexJob, PendingChange, SearchIndex
from sift.exceptions import SiftError
from sift.index import Index
from sift.registry import registry

VIEW_PERMISSION = "django_sift.view_indexjob"
RUN_PERMISSION = "django_sift.add_indexjob"
# Separate from viewing: the sandbox shows every stored field of every document.
SANDBOX_PERMISSION = "django_sift.use_sandbox"


def has_perm(request: HttpRequest, permission: str) -> bool:
    user = request.user
    return isinstance(user, PermissionsMixin | AnonymousUser) and user.has_perm(
        permission
    )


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
                "",
                view(Home.as_view(host=self.host)),
                name="django_sift_searchindex_changelist",
            ),
            # Before the index pages: "analyzers" is a section, not an index.
            path(
                "analyzers/",
                view(Analyzers.as_view(host=self.host)),
                name="django_sift_searchindex_analyzers",
            ),
            path(
                "analyzers/new/",
                view(AnalyzerPage.as_view(host=self.host)),
                name="django_sift_searchindex_analyzer_new",
            ),
            path(
                "analyzers/try/",
                view(AnalyzerTry.as_view(host=self.host)),
                name="django_sift_searchindex_analyzer_try",
            ),
            path(
                "analyzers/<slug:name>/",
                view(AnalyzerPage.as_view(host=self.host)),
                name="django_sift_searchindex_analyzer",
            ),
            path(
                "<str:name>/",
                view(Overview.as_view(host=self.host)),
                name="django_sift_searchindex_detail",
            ),
            path(
                "<str:name>/fields/",
                view(FieldList.as_view(host=self.host)),
                name="django_sift_searchindex_fields",
            ),
            path(
                "<str:name>/fields/<str:field>/",
                view(FieldPage.as_view(host=self.host)),
                name="django_sift_searchindex_field",
            ),
            path(
                "<str:name>/fields/<str:field>/variants/",
                view(FieldVariantsPreview.as_view(host=self.host)),
                name="django_sift_searchindex_field_variants",
            ),
            path(
                "<str:name>/fields/<str:field>/looks/",
                view(FieldLooksPreview.as_view(host=self.host)),
                name="django_sift_searchindex_field_looks",
            ),
            path(
                "<str:name>/add-field/",
                view(AddFieldPage.as_view(host=self.host)),
                name="django_sift_searchindex_add_field",
            ),
            path(
                "<str:name>/forms/",
                view(SearchPages.as_view(host=self.host)),
                name="django_sift_searchindex_forms",
            ),
            path(
                "<str:name>/forms/<str:key>/",
                view(SearchPageBuilder.as_view(host=self.host)),
                name="django_sift_searchindex_form",
            ),
            path(
                "<str:name>/forms/<str:key>/preview/",
                view(SearchPagePreview.as_view(host=self.host)),
                name="django_sift_searchindex_form_preview",
            ),
            path(
                "<str:name>/api/groups/",
                view(self.groups_view),
                name="django_sift_searchindex_groups",
            ),
            path(
                "<str:name>/api/buckets/",
                view(self.buckets_view),
                name="django_sift_searchindex_buckets",
            ),
            path(
                "<str:name>/search/",
                view(Preview.as_view(host=self.host)),
                name="django_sift_searchindex_search",
            ),
            path(
                "<str:name>/preview/curate/",
                view(Curate.as_view(host=self.host)),
                name="django_sift_searchindex_curate",
            ),
            path(
                "<str:name>/relevance/",
                view(Relevance.as_view(host=self.host)),
                name="django_sift_searchindex_relevance",
            ),
            path(
                "<str:name>/relevance/profiles/new/",
                view(ProfilePage.as_view(host=self.host)),
                name="django_sift_searchindex_profile_new",
            ),
            path(
                "<str:name>/relevance/profiles/preview/",
                view(ProfilePreview.as_view(host=self.host)),
                name="django_sift_searchindex_profile_preview",
            ),
            path(
                "<str:name>/relevance/profiles/<slug:key>/",
                view(ProfilePage.as_view(host=self.host)),
                name="django_sift_searchindex_profile",
            ),
            path(
                "<str:name>/merchandising/",
                view(Merchandising.as_view(host=self.host)),
                name="django_sift_searchindex_merchandising",
            ),
            path(
                "<str:name>/merchandising/new/",
                view(CurationPage.as_view(host=self.host)),
                name="django_sift_searchindex_curation_new",
            ),
            path(
                "<str:name>/merchandising/<int:pk>/",
                view(CurationPage.as_view(host=self.host)),
                name="django_sift_searchindex_curation",
            ),
            path(
                "<str:name>/merchandising/preview/",
                view(CurationPreview.as_view(host=self.host)),
                name="django_sift_searchindex_curation_preview",
            ),
            path(
                "<str:name>/merchandising/find/",
                view(CurationFind.as_view(host=self.host)),
                name="django_sift_searchindex_curation_find",
            ),
            path(
                "<str:name>/insights/",
                view(Insights.as_view(host=self.host)),
                name="django_sift_searchindex_insights",
            ),
            path(
                "<str:name>/run/",
                view(self.run_view),
                name="django_sift_searchindex_run",
            ),
        ]

    def _index(self, request: HttpRequest, name: str) -> type[Index]:
        if not self.has_view_permission(request):
            raise PermissionDenied
        if name not in registry:
            raise Http404(f"No search index {name!r}.")
        return registry.get(name)

    @property
    def host(self) -> Host:
        return admin_host(self.admin_site)

    def buckets_view(self, request: HttpRequest, name: str) -> HttpResponse:
        """The bucket editor's live preview (``?field=&buckets=[...]``) and
        suggestions (``&suggest=1``), as JSON."""
        index = self._index(request, name)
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
        except (ValueError, TypeError) as exc:  # bad input, said in the editor
            return JsonResponse({"error": str(exc)}, status=400)
        except SiftError as exc:  # the engine: shown, the editor still works
            return JsonResponse({"error": f"{type(exc).__name__}: {exc}"}, status=502)

    def groups_view(self, request: HttpRequest, name: str) -> HttpResponse:
        """The value-group editor's preview (``?field=&groups=[...]``) and
        suggestions (``&suggest=1``), as JSON."""
        index = self._index(request, name)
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
        except (ValueError, TypeError) as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except SiftError as exc:
            return JsonResponse({"error": f"{type(exc).__name__}: {exc}"}, status=502)

    def run_view(self, request: HttpRequest, name: str) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        index = self._index(request, name)
        if not has_perm(request, RUN_PERMISSION):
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
        if not back.startswith(
            reverse("admin:django_sift_searchindex_detail", args=[name])
        ):
            back = reverse("admin:django_sift_searchindex_detail", args=[name])
        return HttpResponseRedirect(back)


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


@admin.register(PendingChange)
class PendingChangeAdmin(admin.ModelAdmin):
    """Task mode's outbox: changes waiting to be synced, and failures being retried."""

    list_display = [
        "index_name",
        "object_pk",
        "changed_at",
        "attempts",
        "retry_at",
        "short_error",
    ]
    list_filter = ["index_name", "attempts"]
    search_fields = ["index_name", "object_pk", "last_error"]
    readonly_fields = [field.name for field in PendingChange._meta.fields]
    actions = ["retry_now"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description="Last error")
    def short_error(self, change: PendingChange) -> str:
        return change.last_error[:120]

    @admin.action(description="Retry the selected changes now")
    def retry_now(self, request: HttpRequest, queryset: Any) -> None:
        from django_sift.outbox import flush

        queryset.update(retry_at=None)
        report = flush()
        level = messages.ERROR if report.failed else messages.SUCCESS
        self.message_user(
            request,
            f"Synced {report.synced} pending changes, {report.failed} failed.",
            level,
        )
