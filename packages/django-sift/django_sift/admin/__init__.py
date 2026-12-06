"""Admin pages for search: index overview and detail, a search sandbox, job history.

Indexes live in code, so "Search indexes" is backed by the registry and the
backends rather than a table. Viewing needs ``django_sift.view_indexjob``;
running jobs needs ``django_sift.add_indexjob``; the search sandbox, which
shows every stored field, needs ``django_sift.use_sandbox``.
"""

from typing import Any

from django.contrib import admin, messages
from django.contrib.auth.models import AnonymousUser, PermissionsMixin
from django.http import HttpRequest
from django.urls import URLPattern

from django_sift.admin import analyzers as analyzers_admin  # noqa: F401 - registers
from django_sift.admin import fields as fields_admin  # noqa: F401 - registers
from django_sift.admin import rewrites as rewrites
from django_sift.console.hosts import Host, admin_host
from django_sift.console.urls import console_urls
from django_sift.models import IndexJob, PendingChange, SearchIndex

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
        return console_urls(self.host, lambda page: f"django_sift_searchindex_{page}")

    @property
    def host(self) -> Host:
        return admin_host(self.admin_site)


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
        from django_sift.indexing.outbox import flush

        queryset.update(retry_at=None)
        report = flush()
        level = messages.ERROR if report.failed else messages.SUCCESS
        self.message_user(
            request,
            f"Synced {report.synced} pending changes, {report.failed} failed.",
            level,
        )
