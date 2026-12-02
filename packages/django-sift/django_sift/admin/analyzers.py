"""Admin for analyzers: steps explained, presets to start from, and a
"Try it" panel showing what an engine makes of some text, step by step."""

from dataclasses import dataclass
from typing import Any

from django.contrib import admin
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext_lazy as _

from django_sift.models import Analyzer, AnalyzerStep
from sift.analysis import FILTERS, PRESETS, TOKENIZERS, Stage
from sift.backends.features import Feature
from sift.backends.handler import backends

MAX_TRY_TEXT = 500


class AnalyzerStepInline(admin.TabularInline):
    model = AnalyzerStep
    extra = 1
    fields = ["position", "kind", "language", "minimum", "maximum", "explanation"]
    readonly_fields = ["explanation"]

    @admin.display(description=_("what it does"))
    def explanation(self, step: AnalyzerStep) -> str:
        kind = FILTERS.get(step.kind)
        return f"{kind.explanation} ({kind.example})" if kind else ""


@dataclass
class Trial:
    """The "Try it" panel: an analyzer applied to stored text and a search."""

    backend: str
    text: str
    query: str
    stored: list[Stage]
    searched: list[Stage]
    error: str = ""

    @property
    def meets(self) -> list[tuple[str, bool]]:
        """The stored tokens, each marked when a searched token equals it."""
        wanted = set(self.searched[-1].tokens) if self.searched else set()
        final = self.stored[-1].tokens if self.stored else ()
        return [(token, token in wanted) for token in final]

    @property
    def matches(self) -> bool:
        """Whether every searched token is among the stored ones."""
        if not self.searched or not self.stored:
            return False
        return set(self.searched[-1].tokens) <= set(self.stored[-1].tokens)


def analyzing_backends() -> list[str]:
    found = []
    for alias in backends:
        try:
            if backends[alias].features.has(Feature.ANALYZERS):
                found.append(alias)
        except Exception:  # noqa: BLE001, S112 - misconfigured backends aren't offered
            continue
    return found


@admin.register(Analyzer)
class AnalyzerAdmin(admin.ModelAdmin):
    inlines = [AnalyzerStepInline]
    list_display = ["name", "label", "tokenizer", "step_list", "updated_at"]
    search_fields = ["name", "label", "description"]
    fields = ["name", "label", "description", "tokenizer"]
    change_form_template = "admin/django_sift/analyzer/change_form.html"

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
        if object_id is not None and request.method == "GET":
            analyzer = self.get_object(request, object_id)
            if analyzer is not None:
                context["trial"] = self.trial(request, analyzer)
                preset = PRESETS.get(analyzer.name)
                context["example"] = preset.example if preset else ()
                context["analyzing_backends"] = analyzing_backends()
        return super().changeform_view(request, object_id, form_url, context)

    @staticmethod
    def trial(request: HttpRequest, analyzer: Analyzer) -> Trial | None:
        text = request.GET.get("try_text", "")[:MAX_TRY_TEXT]
        query = request.GET.get("try_query", "")[:MAX_TRY_TEXT]
        aliases = analyzing_backends()
        alias = request.GET.get("try_backend") or (aliases[0] if aliases else "")
        if not text or alias not in aliases:
            return Trial(alias, text, query, [], [])
        spec = analyzer.to_spec()
        try:
            stored = backends[alias].explain(spec, text)
            searched = (
                backends[alias].explain(spec, query, searching=True) if query else []
            )
        except Exception as exc:  # noqa: BLE001 - shown in the admin
            return Trial(alias, text, query, [], [], f"{type(exc).__name__}: {exc}")
        return Trial(alias, text, query, stored, searched)
