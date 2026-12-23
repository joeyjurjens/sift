"""Admin for analyzers: steps explained and presets to start from. Trying
one on an engine is on its console page, which the change form links to."""

from typing import Any

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.forms.models import BaseInlineFormSet
from django.http import HttpRequest, HttpResponse
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_lazy as _

from django_sift.console import capabilities
from django_sift.models import Analyzer, AnalyzerStep
from python_sift.exceptions import ConfigurationError
from python_sift.text.analysis import FILTERS, PRESETS, TOKENIZERS
from python_sift.text.analysis import Analyzer as Spec


class AnalyzerSteps(BaseInlineFormSet):
    def clean(self) -> None:
        super().clean()
        if any(self.errors):
            return
        steps = tuple(
            form.instance.to_step()
            for form in self.forms
            if form.cleaned_data.get("kind") and not form.cleaned_data.get("DELETE")
        )
        try:
            Spec("trial", filters=steps)
        except ConfigurationError as exc:
            raise ValidationError(str(exc)) from exc


class AnalyzerStepInline(admin.TabularInline):
    model = AnalyzerStep
    formset = AnalyzerSteps
    extra = 1
    fields = ["position", "kind", "language", "minimum", "maximum", "explanation"]
    readonly_fields = ["explanation"]

    @admin.display(description=_("what it does"))
    def explanation(self, step: AnalyzerStep) -> str:
        kind = FILTERS.get(step.kind)
        return f"{kind.explanation} ({kind.example})" if kind else ""


@admin.register(Analyzer)
class AnalyzerAdmin(admin.ModelAdmin):
    inlines = [AnalyzerStepInline]
    list_display = ["name", "label", "tokenizer", "step_list", "updated_at"]
    search_fields = ["name", "label", "description"]
    fields = ["name", "label", "description", "tokenizer"]
    change_form_template = "admin/django_sift/analyzer/change_form.html"

    def has_module_permission(self, request: HttpRequest) -> bool:
        # Not listed where no engine applies analyzers: they'd change nothing.
        return capabilities.configured().analyzers and super().has_module_permission(
            request
        )

    @admin.display(description=_("steps"))
    def step_list(self, analyzer: Analyzer) -> str:
        return " → ".join(str(step) for step in analyzer.steps.all()) or "—"

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, Any]:
        initial = super().get_changeform_initial_data(request)
        preset = PRESETS.get(request.GET.get("preset", ""))
        if preset is not None:
            initial.update(
                name=f"my_{preset.name}",
                label=preset.label,
                description=preset.good_for,
                tokenizer=preset.tokenizer.kind,
            )
        return initial

    def get_formset_kwargs(
        self, request: HttpRequest, obj: Any, inline: Any, prefix: str
    ) -> dict[str, Any]:
        kwargs = super().get_formset_kwargs(request, obj, inline, prefix)
        preset = PRESETS.get(request.GET.get("preset", ""))
        if preset is not None and request.method == "GET" and obj.pk is None:
            kwargs["initial"] = [
                {
                    "position": (position + 1) * 10,
                    "kind": step.kind,
                    "language": step.options.get("language", ""),
                    "minimum": step.options.get("min"),
                    "maximum": step.options.get("max"),
                }
                for position, step in enumerate(preset.filters)
            ]
        return kwargs

    def get_inline_instances(self, request: HttpRequest, obj: Any = None) -> list[Any]:
        instances = super().get_inline_instances(request, obj)
        preset = PRESETS.get(request.GET.get("preset", ""))
        for instance in instances:
            instance.extra = len(preset.filters) if preset is not None else 1
        return instances

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        context = {
            **(extra_context or {}),
            "presets": PRESETS,
            "tokenizers": TOKENIZERS,
            "steps": FILTERS,
        }
        if object_id is not None:
            analyzer = self.get_object(request, object_id)
            if analyzer is not None:
                context["console_url"] = self._console_url(analyzer)
        return super().changeform_view(request, object_id, form_url, context)

    def _console_url(self, analyzer: Analyzer) -> str:
        """The analyzer's console page, where it can be tried on each engine."""
        try:
            return reverse(
                f"{self.admin_site.name}:django_sift_searchindex_analyzer",
                args=[analyzer.name],
            )
        except NoReverseMatch:
            return ""
