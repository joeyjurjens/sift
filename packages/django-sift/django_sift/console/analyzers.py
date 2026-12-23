"""Analyzers: how text becomes the words searches compare, for the whole
site rather than one index.

Only backends that apply analyzers per field get the section
(``capabilities``). The
page first tries some text and a search through a few analyzers on a real
engine, then lists the built-in analyzers by what each is good for, and
the project's own, with the fields that use each. An analyzer of your own
is edited on its page, with the same try-out of the unsaved steps. Saving
goes through ``django_sift.configuration.changes``, as the assistant's
tools do.
"""

from dataclasses import dataclass, field
from typing import Any

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift.configuration import changes
from django_sift.console import access, capabilities
from django_sift.console.base import ConsolePage, index_title
from django_sift.models import Analyzer, AnalyzerStep, FieldConfig
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError
from python_sift.registry import registry
from python_sift.text.analysis import FILTERS, PRESETS, TOKENIZERS, Stage
from python_sift.text.analysis import Analyzer as Spec
from python_sift.text.languages import LANGUAGES

MAX_TEXT = 500
MAX_COMPARED = 3
DEFAULT_COMPARED = ("standard", "language")
EXTRA_STEPS = 1
EXAMPLE = ("Running shoes for the winter", "run shoe")
"""The try-out's text and search until others are typed."""


SPLITTING = {
    "standard": gettext_lazy("Cut into words"),
    "whitespace": gettext_lazy("Cut at spaces only"),
    "keyword": gettext_lazy("Keep the whole value as one"),
}
"""How each tokenizer reads as the first step of an analyzer."""


def plain_steps(spec: Spec) -> list[str]:
    """An analyzer's steps as people read them: "Cut into words",
    "Lowercase", "Stemming (English)"."""
    tokenizer = spec.tokenizer.kind
    found = [
        str(
            SPLITTING.get(tokenizer)
            or (TOKENIZERS[tokenizer].label if tokenizer in TOKENIZERS else tokenizer)
        )
    ]
    for step in spec.filters:
        label = FILTERS[step.kind].label if step.kind in FILTERS else step.kind
        language = step.options.get("language")
        if language:
            name = LANGUAGES[language].name if language in LANGUAGES else language
            label = f"{label} ({name})"
        found.append(label)
    return found


def ignoring() -> str:
    """The configured engines that match text their own way and ignore
    analyzers, for one sentence; empty when every engine applies them."""
    return capabilities.listed(
        name
        for alias in backends
        if not (found := capabilities.of_backends([alias])).analyzers
        for name in found.engines
    )


@dataclass
class Use:
    label: str
    url: str


def uses(host: Any) -> dict[str, list[Use]]:
    """The fields using each analyzer, by its name: in code, or set in the
    admin (the effective fields hold both)."""
    found: dict[str, list[Use]] = {}
    for index in sorted(registry, key=lambda each: each._meta.name):
        name = index._meta.name
        for field_name, declared in index.get_fields().items():
            inner = declared.element
            analyzer = getattr(inner, "analyzer", None)
            if analyzer is None:
                continue
            found.setdefault(analyzer.name, []).append(
                Use(
                    f"{index_title(index)} › {declared.display_label}",
                    host.url("field", name, field_name),
                )
            )
    return found


@dataclass
class Trial:
    """One analyzer's go at the text and the search."""

    name: str
    label: str
    stored: list[Stage] = field(default_factory=list)
    searched: list[Stage] = field(default_factory=list)
    error: str = ""

    @property
    def tokens(self) -> list[tuple[str, bool]]:
        """The stored tokens, each marked when a searched token equals it."""
        wanted = set(self.searched[-1].tokens) if self.searched else set()
        final = self.stored[-1].tokens if self.stored else ()
        return [(token, token in wanted) for token in final]

    @property
    def finds(self) -> bool | None:
        """Whether every searched token is among the stored ones; None
        without a search."""
        if not self.searched:
            return None
        wanted = set(self.searched[-1].tokens)
        return bool(wanted) and wanted <= {token for token, _ in self.tokens}


def spec_of(name: str) -> Spec | None:
    if name in PRESETS:
        return PRESETS[name]
    mine = Analyzer.objects.filter(name=name).prefetch_related("steps").first()
    try:
        return mine.to_spec() if mine is not None else None
    except ConfigurationError:
        return None


def trying(specs: list[Spec], text: str, query: str, alias: str) -> list[Trial]:
    """Each analyzer's tokens for ``text`` as stored and ``query`` as
    searched, on the backend ``alias``."""
    trials = []
    for spec in specs:
        trial = Trial(spec.name, spec.label or spec.name)
        if text:
            try:
                backend = backends[alias]
                trial.stored = backend.explain(spec, text)
                if query:
                    trial.searched = backend.explain(spec, query, searching=True)
            except Exception as exc:  # noqa: BLE001 - shown on the page
                trial.error = f"{type(exc).__name__}: {exc}"
        trials.append(trial)
    return trials


def _choices() -> list[tuple[str, str]]:
    return [
        *((name, spec.label or name) for name, spec in PRESETS.items()),
        *((mine.name, mine.label or mine.name) for mine in Analyzer.objects.all()),
    ]


def _try_state(data: Any, *, example: bool = False) -> dict[str, Any]:
    """The try-out's inputs from a query string or form, within limits.
    With ``example``, a page opened without any starts from an example, so
    it shows what analyzers do before anything is typed."""
    aliases = backends.supporting(Feature.TEXT_ANALYZERS)
    alias = data.get("backend", "")
    chosen = [n for n in data.getlist("analyzer") if n][:MAX_COMPARED]
    text, query = EXAMPLE if example and "text" not in data else ("", "")
    return {
        "text": data.get("text", text)[:MAX_TEXT],
        "query": data.get("q", query)[:MAX_TEXT],
        "backend": alias if alias in aliases else (aliases[0] if aliases else ""),
        "backends": aliases,
        "chosen": chosen or list(DEFAULT_COMPARED),
    }


class Analyzers(ConsolePage):
    section = "analyzers"
    template_name = "sift/console/analyzers/list.html"
    permissions = access.VIEW_ANALYZERS

    def get(self, request: HttpRequest) -> HttpResponse:
        context = self.context(request, _("Word handling"))
        used = uses(self.host)
        state = _try_state(request.GET, example=True)
        specs = [spec for name in state["chosen"] if (spec := spec_of(name))]
        mine = []
        for analyzer in Analyzer.objects.prefetch_related("steps"):
            try:
                steps = plain_steps(analyzer.to_spec())
            except ConfigurationError as exc:
                steps = [str(exc)]
            mine.append(
                {
                    "analyzer": analyzer,
                    "steps": steps,
                    "used": used.get(analyzer.name, []),
                    "url": self.host.url("analyzer", analyzer.name),
                }
            )
        context.update(
            ignoring=ignoring(),
            presets=[
                {
                    "spec": spec,
                    "steps": plain_steps(spec),
                    "used": used.get(name, []),
                    "copy_url": f"{self.host.url('analyzer_new')}?preset={name}",
                }
                for name, spec in PRESETS.items()
            ],
            mine=mine,
            choices=_choices(),
            state=state,
            trials=trying(specs, state["text"], state["query"], state["backend"])
            if state["backend"]
            else [],
            try_url=self.host.url("analyzer_try"),
            new_url=self.host.url("analyzer_new"),
            can_edit=access.has_perm(request, *access.EDIT_ANALYZERS),
        )
        return self.respond(request, context)


class StepForm(forms.ModelForm):
    delete = forms.BooleanField(
        label=gettext_lazy("Remove"),
        required=False,
        help_text=gettext_lazy("Leave this step out when saving."),
    )

    class Meta:
        model = AnalyzerStep
        fields = ["kind", "language", "minimum", "maximum"]

    def step(self) -> dict[str, Any] | None:
        """The step as ``changes.analyzer_steps`` takes it; None when empty
        or removed."""
        data = self.cleaned_data
        if data.get("delete") or not data.get("kind"):
            return None
        return {
            "kind": data["kind"],
            "language": data.get("language") or "",
            "min": data.get("minimum"),
            "max": data.get("maximum"),
        }


class AnalyzerForm(forms.ModelForm):
    class Meta:
        model = Analyzer
        fields = ["name", "label", "description", "tokenizer"]
        widgets = {
            "tokenizer": forms.RadioSelect,
            "description": forms.Textarea(attrs={"rows": 2}),
        }


class AnalyzerEditor:
    """An analyzer's fields and its steps as rows, saved and tried whole."""

    def __init__(self, analyzer: Analyzer, data: Any = None, preset: str = "") -> None:
        self.analyzer = analyzer
        initial_steps: list[dict[str, Any]] = []
        form_initial: dict[str, Any] = {}
        if analyzer.pk:
            initial_steps = [
                {
                    "kind": step.kind,
                    "language": step.language,
                    "minimum": step.minimum,
                    "maximum": step.maximum,
                }
                for step in analyzer.steps.all()
            ]
        elif preset in PRESETS:
            spec = PRESETS[preset]
            form_initial = {
                "name": f"my_{preset}",
                "label": spec.label,
                "description": spec.good_for,
                "tokenizer": spec.tokenizer.kind,
            }
            initial_steps = [
                {
                    "kind": step.kind,
                    "language": step.options.get("language", ""),
                    "minimum": step.options.get("min"),
                    "maximum": step.options.get("max"),
                }
                for step in spec.filters
            ]
        self.form = AnalyzerForm(data, instance=analyzer, initial=form_initial)
        if analyzer.pk:
            # The name is what fields refer to: it stays.
            self.form.fields["name"].disabled = True
        count = len(initial_steps) + EXTRA_STEPS
        if data is not None:
            count = min(int(data.get("steps-count") or 0) or count, 50)
        self.rows = [
            StepForm(
                data,
                prefix=f"step-{number}",
                initial=initial_steps[number] if number < len(initial_steps) else None,
            )
            for number in range(count)
        ]
        for row in self.rows:
            row.fields["kind"].required = False
        self.count = count

    def is_valid(self) -> bool:
        valid = self.form.is_valid()
        return self.steps_valid() and valid

    def steps(self) -> list[dict[str, Any]]:
        if not self.form.is_bound:
            # The page as it opens: the saved steps, or the preset's.
            return [
                {
                    "kind": row.initial["kind"],
                    "language": row.initial.get("language") or "",
                    "min": row.initial.get("minimum"),
                    "max": row.initial.get("maximum"),
                }
                for row in self.rows
                if row.initial and row.initial.get("kind")
            ]
        return [step for row in self.rows if (step := row.step()) is not None]

    def tokenizer(self) -> str:
        """The tokenizer as the page stands."""
        form = self.form
        if form.is_bound:
            return str(form.data.get("tokenizer") or "standard")
        return str(
            form.initial.get("tokenizer") or self.analyzer.tokenizer or "standard"
        )

    def blank_row(self) -> StepForm:
        """A row for steps added on the page; its number is filled in there."""
        row = StepForm(prefix="step-__n__")
        row.fields["kind"].required = False
        return row

    def steps_valid(self) -> bool:
        return all([row.is_valid() for row in self.rows])  # noqa: C419 - every row shows its errors

    def draft(self, tokenizer: str, label: str = "") -> Spec:
        """The analyzer as the page stands, saved or not."""
        spec = changes.analyzer_spec(tokenizer, self.steps(), name="draft")
        return Spec(
            spec.name,
            tokenizer=spec.tokenizer,
            filters=spec.filters,
            label=label or _("This one"),
        )

    @transaction.atomic
    def save(self) -> Analyzer:
        data = self.form.cleaned_data
        return changes.save_analyzer(
            self.analyzer.name or data["name"],
            tokenizer=data["tokenizer"],
            steps=self.steps(),
            label=data["label"],
            description=data["description"],
        )


class AnalyzerPage(ConsolePage):
    section = "analyzers"
    template_name = "sift/console/analyzers/page.html"
    permissions = access.VIEW_ANALYZERS
    edit_permissions = access.EDIT_ANALYZERS

    def analyzer(self, name: str | None) -> Analyzer:
        if name is None:
            return Analyzer()
        found = Analyzer.objects.filter(name=name).first()
        if found is None:
            raise Http404(f"No analyzer {name!r} of your own.")
        return found

    def get(self, request: HttpRequest, name: str | None = None) -> HttpResponse:
        editor = AnalyzerEditor(
            self.analyzer(name), preset=request.GET.get("preset", "")
        )
        return self._page(request, editor)

    def post(self, request: HttpRequest, name: str | None = None) -> HttpResponse:
        analyzer = self.analyzer(name)
        if request.POST.get("action") == "delete" and analyzer.pk:
            changes.delete_analyzer(analyzer)
            messages.success(
                request,
                _("Deleted %(name)s. Fields that used it go back to their default.")
                % {"name": analyzer.name},
            )
            return HttpResponseRedirect(self.host.url("analyzers"))
        editor = AnalyzerEditor(analyzer, request.POST)
        if editor.is_valid():
            try:
                saved = editor.save()
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                used = len(uses(self.host).get(saved.name, []))
                message = _("Saved %(name)s.") % {"name": saved.name}
                if used:
                    message += " " + _("The fields using it apply it after a rebuild.")
                messages.success(request, message)
                return HttpResponseRedirect(self.host.url("analyzer", saved.name))
        else:
            messages.error(request, _("Some entries need a look; nothing was saved."))
        return self._page(request, editor)

    def _page(self, request: HttpRequest, editor: AnalyzerEditor) -> HttpResponse:
        analyzer = editor.analyzer
        title = (
            _("Word handling “%(name)s”") % {"name": analyzer.name}
            if analyzer.pk
            else _("Your own word handling")
        )
        context = self.context(request, title)
        state = _try_state(request.GET, example=True)
        chosen = editor.tokenizer()
        context.update(
            editor=editor,
            analyzer=analyzer,
            used=uses(self.host).get(analyzer.name, []) if analyzer.pk else [],
            used_admin=FieldConfig.objects.filter(analyzer=analyzer).count()
            if analyzer.pk
            else 0,
            tokenizer_cards=[
                {"name": name, "kind": kind, "chosen": name == chosen}
                for name, kind in TOKENIZERS.items()
            ],
            blank_row=editor.blank_row(),
            steps=FILTERS,
            step_options={
                name: [option.name for option in kind.options]
                for name, kind in FILTERS.items()
            },
            state=state,
            trials=self._trials(editor, state),
            list_url=self.host.url("analyzers"),
            try_url=self.host.url("analyzer_try"),
            can_edit=access.has_perm(request, *access.EDIT_ANALYZERS),
        )
        return self.respond(request, context)

    @staticmethod
    def _trials(editor: AnalyzerEditor, state: dict[str, Any]) -> list[Trial]:
        if not state["backend"] or (editor.form.is_bound and not editor.steps_valid()):
            return []
        try:
            draft = editor.draft(editor.tokenizer(), editor.analyzer.label)
        except changes.ChangeError:
            return []
        return trying([draft], state["text"], state["query"], state["backend"])


class AnalyzerTry(ConsolePage):
    """The try-out as an HTML fragment: chosen analyzers by name, or the
    editor's unsaved steps (``draft``)."""

    section = "analyzers"
    template_name = "sift/console/analyzers/trials.html"
    permissions = access.VIEW_ANALYZERS

    def post(self, request: HttpRequest) -> HttpResponse:
        state = _try_state(request.POST)
        error = ""
        specs: list[Spec] = []
        if request.POST.get("draft"):
            editor = AnalyzerEditor(Analyzer(), request.POST)
            if editor.steps_valid():
                try:
                    specs = [
                        editor.draft(
                            request.POST.get("tokenizer") or "standard",
                            request.POST.get("label", ""),
                        )
                    ]
                except changes.ChangeError as exc:
                    error = str(exc)
            else:
                error = _("Fix the marked steps to try them.")
        else:
            specs = [spec for name in state["chosen"] if (spec := spec_of(name))]
        trials = (
            trying(specs, state["text"], state["query"], state["backend"])
            if state["backend"]
            else []
        )
        return TemplateResponse(
            request,
            self.template_name,
            {"trials": trials, "state": state, "error": error},
        )
