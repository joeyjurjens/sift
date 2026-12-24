"""The console's pages as URL patterns, for whatever hosts it: the Django
admin (``django_sift.admin``), Wagtail's admin (django-sift-wagtail), or a
project's own. ``console_urls(host, name)`` gives every page, each view
wrapped by the host (its login and access checks) and named by ``name``
(the host's ``url_name`` without its namespace)."""

from collections.abc import Callable

from django.apps import apps
from django.contrib import messages
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
)
from django.urls import URLPattern, path
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from django_sift.console import access, languages
from django_sift.console.analyzers import AnalyzerPage, Analyzers, AnalyzerTry
from django_sift.console.api import BucketsApi, GroupsApi
from django_sift.console.base import ANALYTICS, IndexPage, index_title
from django_sift.console.fields import (
    AddFieldPage,
    FieldCleaningPreview,
    FieldList,
    FieldLooksPreview,
    FieldPage,
    FieldVariantsPreview,
)
from django_sift.console.home import Home
from django_sift.console.hosts import Host
from django_sift.console.merchandising import (
    CurationFind,
    CurationPage,
    CurationPreview,
    Merchandising,
)
from django_sift.console.overview import Overview
from django_sift.console.ranking_rules import (
    RankingRulePage,
    RankingRulePreview,
    RankingRules,
    RankingRuleValues,
)
from django_sift.console.relevance import ProfilePage, ProfilePreview, Relevance
from django_sift.console.search_pages import (
    SearchPageBuilder,
    SearchPagePreview,
    SearchPages,
)
from django_sift.console.search_preview import Curate, Preview
from django_sift.console.search_suggestions import SuggestionsPage, SuggestionsPreview
from django_sift.indexing.jobs import start_job
from django_sift.models import IndexJob


class RunJob(IndexPage):
    """Start an index job (set up, update, rebuild), then back to the page."""

    edit_permissions = (access.RUN,)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        index = self.index
        action = request.POST.get("action", "")
        backend = request.POST.get("backend", "")
        partition = request.POST.get("partition", "")
        partitions = index._meta.partitions
        if (
            action not in IndexJob.Action.values
            or backend not in index._meta.backends
            or (partition and (partitions is None or partition not in partitions.all()))
        ):
            messages.error(
                request, _("That can't be run: unknown action, storage or part.")
            )
        else:
            job = start_job(
                index, backend, action, user=request.user, partition=partition
            )
            level = (
                messages.ERROR
                if job.status == IndexJob.Status.FAILED
                else messages.SUCCESS
            )
            part = (
                languages.language_name(partition)
                if partition and partitions is not None and partitions.language
                else partition
            )
            done = _("%(action)s %(index)s%(part)s: %(status)s") % {
                "action": job.get_action_display(),
                "index": index_title(index),
                "part": f" · {part}" if part else "",
                "status": job.get_status_display().lower(),
            }
            if job.documents:
                done += ngettext(
                    ", %(count)d item.", ", %(count)d items.", job.documents
                ) % {"count": job.documents}
            else:
                done += "."
            messages.add_message(
                request, level, done + (f" {job.error}" if job.error else "")
            )
        back = request.POST.get("next", "")
        if not back.startswith(self.host.url("detail", name)):
            back = self.host.url("detail", name)
        return HttpResponseRedirect(back)


def console_urls(host: Host, name: Callable[[str], str]) -> list[URLPattern]:
    return [*_core_urls(host, name), *_analytics_urls(host, name)]


def _analytics_urls(host: Host, name: Callable[[str], str]) -> list[URLPattern]:
    """Insights, when analytics is installed."""
    if not apps.is_installed(ANALYTICS):
        return []
    from django_sift.contrib.analytics.console import Insights

    return [
        path(
            "<str:name>/insights/",
            host.wrap(Insights.as_view(host=host)),
            name=name("insights"),
        )
    ]


def _core_urls(host: Host, name: Callable[[str], str]) -> list[URLPattern]:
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
            "<str:name>/fields/<str:field>/cleaning/",
            host.wrap(FieldCleaningPreview.as_view(host=host)),
            name=name("field_cleaning"),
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
            "<str:name>/forms/<str:key>/suggestions/",
            host.wrap(SuggestionsPage.as_view(host=host)),
            name=name("form_suggestions"),
        ),
        path(
            "<str:name>/forms/<str:key>/suggestions/preview/",
            host.wrap(SuggestionsPreview.as_view(host=host)),
            name=name("form_suggestions_preview"),
        ),
        path(
            "<str:name>/api/groups/",
            host.wrap(GroupsApi.as_view(host=host)),
            name=name("groups"),
        ),
        path(
            "<str:name>/api/buckets/",
            host.wrap(BucketsApi.as_view(host=host)),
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
            "<str:name>/ranking-rules/",
            host.wrap(RankingRules.as_view(host=host)),
            name=name("ranking_rules"),
        ),
        path(
            "<str:name>/ranking-rules/new/",
            host.wrap(RankingRulePage.as_view(host=host)),
            name=name("ranking_rule_new"),
        ),
        path(
            "<str:name>/ranking-rules/<int:pk>/",
            host.wrap(RankingRulePage.as_view(host=host)),
            name=name("ranking_rule"),
        ),
        path(
            "<str:name>/ranking-rules/preview/",
            host.wrap(RankingRulePreview.as_view(host=host)),
            name=name("ranking_rule_preview"),
        ),
        path(
            "<str:name>/ranking-rules/values/",
            host.wrap(RankingRuleValues.as_view(host=host)),
            name=name("ranking_rule_values"),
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
            "<str:name>/run/",
            host.wrap(RunJob.as_view(host=host)),
            name=name("run"),
        ),
    ]
