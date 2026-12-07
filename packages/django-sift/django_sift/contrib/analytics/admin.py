"""The recorded searches as an admin list, read-only. The console's
Insights show the same counts per period, with ways to act on them."""

from typing import Any
from urllib.parse import urlencode

from django.contrib import admin
from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.translation import gettext_lazy as _

from django_sift.contrib.analytics.models import SearchQueryDay


class NoResultsFilter(admin.SimpleListFilter):
    title = _("results")
    parameter_name = "results"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, Any]]:
        return [
            ("none", _("Sometimes found nothing")),
            ("always", _("Always found nothing")),
        ]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> Any:
        if self.value() == "none":
            return queryset.filter(zero_results__gt=0)
        if self.value() == "always":
            return queryset.filter(zero_results=F("searches"))
        return queryset


@admin.register(SearchQueryDay)
class SearchQueryDayAdmin(admin.ModelAdmin):
    """What visitors searched for, per day. Searches that find nothing are
    where synonyms and curations help most, so each row links to both."""

    list_display = [
        "query",
        "index_name",
        "day",
        "searches",
        "visitors",
        "zero_results",
        "clicks",
        "improve",
    ]
    list_filter = [NoResultsFilter, "index_name"]
    date_hierarchy = "day"
    search_fields = ["query"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description=_("Improve"))
    def improve(self, row: SearchQueryDay) -> SafeString | str:
        try:
            relevance = reverse(
                "admin:django_sift_searchindex_relevance", args=[row.index_name]
            )
            curation = reverse(
                "admin:django_sift_searchindex_curation_new", args=[row.index_name]
            )
        except NoReverseMatch:
            return ""
        return format_html(
            '<a href="{}?{}">{}</a> · <a href="{}?{}">{}</a>',
            relevance,
            urlencode({"rule": f"{row.query}, "}),
            _("Add synonyms"),
            curation,
            urlencode({"q": row.query}),
            _("Curate"),
        )
