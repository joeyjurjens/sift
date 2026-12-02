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
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse

from django_sift import changes, configuration, managed_forms
from django_sift.admin import analyzers as analyzers_admin  # noqa: F401 - registers
from django_sift.admin import buckets as bucket_editor
from django_sift.admin import fields as fields_admin  # noqa: F401 - registers
from django_sift.admin import rewrites as rewrites
from django_sift.admin import value_groups
from django_sift.admin.editor import FieldsEditor
from django_sift.admin.form_editor import FormEditor
from django_sift.admin.sandbox import Sandbox
from django_sift.admin.status import backend_status, field_rows
from django_sift.jobs import start_job
from django_sift.models import IndexJob, PendingChange, SearchIndex
from sift.backends.features import Feature
from sift.backends.handler import backends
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
                "", view(self.overview_view), name="django_sift_searchindex_changelist"
            ),
            path(
                "<str:name>/",
                view(self.detail_view),
                name="django_sift_searchindex_detail",
            ),
            path(
                "<str:name>/fields/",
                view(self.fields_view),
                name="django_sift_searchindex_fields",
            ),
            path(
                "<str:name>/forms/",
                view(self.forms_view),
                name="django_sift_searchindex_forms",
            ),
            path(
                "<str:name>/forms/<str:key>/",
                view(self.forms_view),
                name="django_sift_searchindex_form",
            ),
            path(
                "<str:name>/fields/groups/",
                view(self.groups_view),
                name="django_sift_searchindex_groups",
            ),
            path(
                "<str:name>/fields/buckets/",
                view(self.buckets_view),
                name="django_sift_searchindex_buckets",
            ),
            path(
                "<str:name>/search/",
                view(self.search_view),
                name="django_sift_searchindex_search",
            ),
            path(
                "<str:name>/run/",
                view(self.run_view),
                name="django_sift_searchindex_run",
            ),
        ]

    def _context(
        self, request: HttpRequest, title: str, **extra: Any
    ) -> dict[str, Any]:
        return {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": title,
            "can_run": has_perm(request, RUN_PERMISSION),
            **extra,
        }

    def _index(self, request: HttpRequest, name: str) -> type[Index]:
        if not self.has_view_permission(request):
            raise PermissionDenied
        if name not in registry:
            raise Http404(f"No search index {name!r}.")
        return registry.get(name)

    @staticmethod
    def _source_label(index: type[Index]) -> str:
        get_model = getattr(index, "get_model", None)
        return get_model()._meta.label if callable(get_model) else ""

    def overview_view(self, request: HttpRequest) -> HttpResponse:
        if not self.has_view_permission(request):
            raise PermissionDenied
        rows = []
        for index in sorted(registry, key=lambda index: index._meta.name):
            name = index._meta.name
            rows.append(
                {
                    "name": name,
                    "description": index._meta.description,
                    "source": self._source_label(index),
                    "backends": [
                        backend_status(index, alias) for alias in index._meta.backends
                    ],
                    "last_job": IndexJob.objects.filter(index_name=name).first(),
                    "pending": PendingChange.objects.filter(index_name=name).count(),
                    "failing": PendingChange.objects.filter(
                        index_name=name, attempts__gt=0
                    ).count(),
                    "url": reverse("admin:django_sift_searchindex_detail", args=[name]),
                }
            )
        return TemplateResponse(
            request,
            "admin/django_sift/searchindex/overview.html",
            self._context(request, "Search indexes", rows=rows),
        )

    def _index_context(
        self, request: HttpRequest, index: type[Index], tab: str, **extra: Any
    ) -> dict[str, Any]:
        """What every tab of an index's page shows: the tabs, and pending
        rebuilds and configuration notices, so they're never missed."""
        name = index._meta.name
        statuses = [backend_status(index, alias) for alias in index._meta.backends]
        return self._context(
            request,
            f"Search index {name}",
            tab=tab,
            tabs={
                key: reverse(f"admin:django_sift_searchindex_{view}", args=[name])
                for key, view in (
                    ("overview", "detail"),
                    ("fields", "fields"),
                    ("forms", "forms"),
                    ("search", "search"),
                )
            },
            index_name=name,
            description=index._meta.description,
            backends=statuses,
            pending_any=any(status.pending for status in statuses),
            notices=configuration.notices(index),
            run_url=reverse("admin:django_sift_searchindex_run", args=[name]),
            **extra,
        )

    def detail_view(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self._index(request, name)
        context = self._index_context(
            request,
            index,
            "overview",
            fields=field_rows(index),
            jobs=IndexJob.objects.filter(index_name=name)[:10],
            actions=IndexJob.Action.choices,
        )
        return TemplateResponse(
            request, "admin/django_sift/searchindex/detail.html", context
        )

    def fields_view(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self._index(request, name)
        can_edit = has_perm(request, "django_sift.change_fieldsetting") and has_perm(
            request, "django_sift.change_addedfield"
        )
        if request.method == "POST":
            if not can_edit:
                raise PermissionDenied
            editor = FieldsEditor(index, request.POST)
            if editor.is_valid():
                added = editor.save()
                configuration.loader.invalidate()
                messages.success(
                    request,
                    "Saved the fields."
                    + (f" Added: {', '.join(added)}." if added else ""),
                )
                return HttpResponseRedirect(request.path)
            messages.error(request, "Some fields need a look; nothing was saved.")
        else:
            editor = FieldsEditor(index)
        context = self._index_context(
            request,
            index,
            "fields",
            editor=editor,
            can_edit=can_edit,
            buckets_url=reverse("admin:django_sift_searchindex_buckets", args=[name]),
            groups_url=reverse("admin:django_sift_searchindex_groups", args=[name]),
        )
        return TemplateResponse(
            request, "admin/django_sift/searchindex/fields.html", context
        )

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

    def forms_view(
        self, request: HttpRequest, name: str, key: str | None = None
    ) -> HttpResponse:
        """The Search forms tab: the index's managed forms, one edited at a time."""
        index = self._index(request, name)
        managed = managed_forms.forms_for(index)
        chosen = next((form for form in managed if form.key == key), None)
        if chosen is None:
            if key is not None:
                raise Http404(f"No managed search form {key!r} for {name}.")
            chosen = managed[0]
        can_edit = all(
            has_perm(request, f"django_sift.{action}_formsetting")
            for action in ("add", "change", "delete")
        )
        here = reverse("admin:django_sift_searchindex_form", args=[name, chosen.key])
        if request.method == "POST":
            if not can_edit:
                raise PermissionDenied
            editor = FormEditor(chosen, request.POST)
            if editor.is_valid():
                try:
                    added = editor.save()
                except changes.ChangeError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(
                        request,
                        f"Saved {chosen.title}."
                        + (f" Added: {', '.join(added)}." if added else ""),
                    )
                    return HttpResponseRedirect(here)
            else:
                messages.error(request, "Some entries need a look; nothing was saved.")
        else:
            editor = FormEditor(chosen)
        context = self._index_context(
            request,
            index,
            "forms",
            chosen=chosen,
            form_links=[
                (
                    form,
                    reverse(
                        "admin:django_sift_searchindex_form", args=[name, form.key]
                    ),
                )
                for form in managed
            ],
            editor=editor,
            can_edit=can_edit,
            code_path=f"{chosen.form_class.__module__}.{chosen.form_class.__qualname__}",
            buckets_url=reverse("admin:django_sift_searchindex_buckets", args=[name]),
        )
        return TemplateResponse(
            request, "admin/django_sift/searchindex/forms.html", context
        )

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

    def search_view(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self._index(request, name)
        aliases = list(index._meta.backends)
        backend = request.GET.get("backend", aliases[0])
        if backend not in backends:
            backend = aliases[0]
        can_sandbox = has_perm(request, SANDBOX_PERMISSION)
        ran = can_sandbox and "sandbox" in request.GET
        sandbox = Sandbox.for_request(index, request.GET if ran else None, backend)
        if ran:
            sandbox.run()
        context = self._index_context(
            request,
            index,
            "search",
            analysis=self._analysis(index, request, backend) if can_sandbox else None,
            sandbox=sandbox,
            sandbox_ran=ran,
            can_sandbox=can_sandbox,
            sandbox_backends=list(backends),
        )
        return TemplateResponse(
            request, "admin/django_sift/searchindex/search.html", context
        )

    @staticmethod
    def _analysis(
        index: type[Index], request: HttpRequest, alias: str
    ) -> dict[str, Any]:
        """The "Analyze text" form: how a field's text analysis tokenizes some text."""
        engine = backends[alias]
        fields = [boost.field for boost in index.searchable_fields()]
        result: dict[str, Any] = {
            "available": engine.features.has(Feature.ANALYZE),
            "fields": fields,
            "field": request.GET.get("analyze_field", fields[0] if fields else ""),
            "text": request.GET.get("analyze_text", "")[:500],
            "tokens": None,
            "error": "",
        }
        if result["available"] and result["text"] and result["field"] in fields:
            try:
                result["tokens"] = engine.analyze(
                    index, result["field"], result["text"]
                )
            except Exception as exc:  # noqa: BLE001 - shown in the admin
                result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    def run_view(self, request: HttpRequest, name: str) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        index = self._index(request, name)
        if not has_perm(request, RUN_PERMISSION):
            raise PermissionDenied
        action = request.POST.get("action", "")
        backend = request.POST.get("backend", "")
        if action not in IndexJob.Action.values or backend not in index._meta.backends:
            messages.error(request, "Unknown action or backend.")
        else:
            job = start_job(index, backend, action, user=request.user)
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
