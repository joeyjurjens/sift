"""Admin for synonyms and curations, with previews of what they do."""

from typing import Any
from urllib.parse import urlencode

from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import F
from django.db.models import Field as ModelField
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString

from django_sift.models import Curation, SearchQuery, StopwordList, SynonymRule
from sift.query import stopwords
from sift.query.synonyms import InvalidRule, parse
from sift.registry import registry


def index_choices(*, allow_all: bool) -> list[tuple[str, str]]:
    names = sorted(index._meta.name for index in registry)
    return ([("", "All indexes")] if allow_all else []) + [(n, n) for n in names]


def index_field(db_field: ModelField, *, allow_all: bool) -> forms.Field:
    return forms.ChoiceField(
        choices=lambda: index_choices(allow_all=allow_all),
        required=not allow_all,
        label=db_field.verbose_name,
        help_text=db_field.help_text,
    )


def sandbox_url(index_name: str, query: str) -> str:
    url = reverse("admin:django_sift_searchindex_search", args=[index_name])
    return f"{url}?{urlencode({'q': query})}"


@admin.register(SynonymRule)
class SynonymRuleAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited in each index's Relevance section; reachable here by URL.
        return False

    list_display = ["rule", "index_label", "enabled", "note", "updated_at"]
    list_editable = ["enabled"]
    list_filter = ["enabled", "index_name"]
    search_fields = ["rule", "note"]
    fields = ["rule", "index_name", "enabled", "note", "expands"]
    readonly_fields = ["expands"]

    def formfield_for_dbfield(
        self, db_field: ModelField, request: HttpRequest, **kwargs: Any
    ) -> forms.Field | None:
        if db_field.name == "index_name":
            return index_field(db_field, allow_all=True)
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @admin.display(description="Index", ordering="index_name")
    def index_label(self, rule: SynonymRule) -> str:
        return rule.index_name or "All indexes"

    @admin.display(description="Searches become")
    def expands(self, rule: SynonymRule) -> SafeString | str:
        if not rule.rule:
            return "Save the rule to see how searches are expanded."
        try:
            synonyms = parse([rule.rule])
        except InvalidRule as exc:
            return str(exc)
        return format_html(
            "<ul style='margin: 0; padding-left: 1rem'>{}</ul>",
            format_html_join(
                "",
                "<li>“{}” → {}</li>",
                (
                    (
                        " ".join(term),
                        ", ".join(f"“{' '.join(target)}”" for target in targets),
                    )
                    for term, targets in synonyms.mapping.items()
                ),
            ),
        )


@admin.register(StopwordList)
class StopwordListAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited in each index's Relevance section; reachable here by URL.
        return False

    list_display = ["index_label", "word_count", "enabled", "note", "updated_at"]
    list_editable = ["enabled"]
    list_filter = ["enabled", "index_name"]
    search_fields = ["words", "note"]
    fields = ["index_name", "words", "enabled", "note", "left_out"]
    readonly_fields = ["left_out"]

    def formfield_for_dbfield(
        self, db_field: ModelField, request: HttpRequest, **kwargs: Any
    ) -> forms.Field | None:
        if db_field.name == "index_name":
            return index_field(db_field, allow_all=True)
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @admin.display(description="Index", ordering="index_name")
    def index_label(self, stoplist: StopwordList) -> str:
        return stoplist.index_name or "All indexes"

    @admin.display(description="Words")
    def word_count(self, stoplist: StopwordList) -> int:
        return len(stopwords.parse(stoplist.words))

    @admin.display(description="Left out of searches")
    def left_out(self, stoplist: StopwordList) -> SafeString | str:
        words = sorted(stopwords.parse(stoplist.words or ""))
        if not words:
            return "Save the list to see the words searches leave out."
        return format_html_join(
            " ", '<span class="sift-tag">{}</span>', ((w,) for w in words)
        )


class IdLinesField(forms.Field):
    """A list of document ids, edited one per line (or comma-separated)."""

    widget = forms.Textarea(attrs={"rows": 4, "cols": 40})

    def prepare_value(self, value: Any) -> str:
        if isinstance(value, list | tuple):
            return "\n".join(str(item) for item in value)
        return value or ""

    def to_python(self, value: Any) -> list[str]:
        if isinstance(value, list | tuple):
            return [str(item) for item in value]
        items = (
            item.strip()
            for line in str(value or "").splitlines()
            for item in line.split(",")
        )
        return list(dict.fromkeys(item for item in items if item))


@admin.register(Curation)
class CurationAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited in each index's Merchandising section; reachable here by URL.
        return False

    list_display = [
        "query",
        "match_type",
        "index_name",
        "pinned_count",
        "hidden_count",
        "enabled",
        "active_from",
        "active_until",
        "try_it",
    ]
    list_editable = ["enabled"]
    list_filter = ["enabled", "match_type", "index_name"]
    search_fields = ["query", "note"]
    fieldsets = [
        (None, {"fields": ["index_name", "query", "match_type", "enabled", "note"]}),
        (
            "Results",
            {
                "fields": [
                    "pinned",
                    "pinned_preview",
                    "hidden",
                    "hidden_preview",
                ]
            },
        ),
        ("Schedule", {"fields": ["active_from", "active_until"]}),
    ]
    readonly_fields = ["pinned_preview", "hidden_preview"]

    def formfield_for_dbfield(
        self, db_field: ModelField, request: HttpRequest, **kwargs: Any
    ) -> forms.Field | None:
        if db_field.name == "index_name":
            return index_field(db_field, allow_all=False)
        if db_field.name in ("pinned", "hidden"):
            return IdLinesField(
                label=db_field.verbose_name.capitalize(),
                help_text=f"{db_field.help_text} One per line.",
                required=False,
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @admin.display(description="Pinned")
    def pinned_count(self, curation: Curation) -> int:
        return len(curation.pinned)

    @admin.display(description="Hidden")
    def hidden_count(self, curation: Curation) -> int:
        return len(curation.hidden)

    @admin.display(description="Try it")
    def try_it(self, curation: Curation) -> SafeString | str:
        if curation.index_name not in registry:
            return "—"
        return format_html(
            '<a href="{}">Search</a>', sandbox_url(curation.index_name, curation.query)
        )

    @admin.display(description="Pinned, as found")
    def pinned_preview(self, curation: Curation) -> SafeString | str:
        return self._preview(curation, curation.pinned)

    @admin.display(description="Hidden, as found")
    def hidden_preview(self, curation: Curation) -> SafeString | str:
        return self._preview(curation, curation.hidden)

    def _preview(self, curation: Curation, ids: tuple[str, ...]) -> SafeString | str:
        """Each id with the object it names, so typos show up before visitors see them."""
        if not ids:
            return "—"
        if curation.index_name not in registry:
            return "Pick an index and save to look these up."
        index = registry.get(curation.index_name)
        get_document_id = getattr(index, "get_document_id", None)
        if not callable(get_document_id):
            return ", ".join(ids)
        try:
            found = {get_document_id(obj): str(obj) for obj in index.load_objects(ids)}
        except (NotImplementedError, ValueError, ValidationError):
            found = {}
        rows = format_html_join(
            "",
            "<li><code>{}</code> {}</li>",
            ((doc_id, found.get(doc_id, "✗ not found")) for doc_id in ids),
        )
        link = format_html(
            '<a href="{}">Try this search</a>',
            sandbox_url(curation.index_name, curation.query),
        )
        return format_html(
            "<ul style='margin: 0; padding-left: 1rem'>{}</ul>{}", rows, link
        )


class NoResultsFilter(admin.SimpleListFilter):
    title = "results"
    parameter_name = "results"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("none", "Sometimes found nothing"), ("always", "Always found nothing")]

    def queryset(self, request: HttpRequest, queryset: Any) -> Any:
        if self.value() == "none":
            return queryset.filter(zero_results__gt=0)
        if self.value() == "always":
            return queryset.filter(zero_results=F("searches"))
        return queryset


@admin.register(SearchQuery)
class SearchQueryAdmin(admin.ModelAdmin):
    """What visitors search for (``SEARCH_ANALYTICS``), most searched first.

    Queries that find nothing are where synonyms and curations help most, so
    each row links to a prefilled synonym rule and curation.
    """

    list_display = [
        "query",
        "index_name",
        "searches",
        "zero_results",
        "last_seen",
        "improve",
    ]
    list_filter = [NoResultsFilter, "index_name"]
    search_fields = ["query"]
    readonly_fields = [field.name for field in SearchQuery._meta.fields]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description="Improve")
    def improve(self, row: SearchQuery) -> SafeString:
        synonym = reverse("admin:django_sift_synonymrule_add")
        curation = reverse("admin:django_sift_curation_add")
        return format_html(
            '<a href="{}?{}">Add synonyms</a> · <a href="{}?{}">Curate</a>',
            synonym,
            urlencode({"rule": f"{row.query}, ", "index_name": row.index_name}),
            curation,
            urlencode({"query": row.query, "index_name": row.index_name}),
        )
