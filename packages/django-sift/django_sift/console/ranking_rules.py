"""Moving results up or down (``models.RankingRule``): "in stock first",
"sale items lower this week".

A list of the index's rules, each a sentence with a switch, and a page per
rule: which items it moves, how far, and for which searches. The page
compares real results without the rule and with it as it stands, saved or
not (``rewrites.trying_ranking_rule``). Saving applies at once, without a
rebuild.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from django import forms
from django.contrib import messages
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from django_sift.configuration import ranking_rules, rewrites
from django_sift.configuration.ranking_rules import (
    MAX_CONDITIONS,
    OPERATOR_LABELS,
    OPERATORS,
    ConditionError,
    Effect,
    Kind,
    Operator,
    SavedRule,
    ScheduledRankingRule,
)
from django_sift.console import access, capabilities
from django_sift.console.base import IndexPage, console_search, index_title
from django_sift.console.capabilities import Capabilities
from django_sift.console.controls import SwitchField, WeightField
from django_sift.console.merchandising import status_of
from django_sift.console.previews.value_groups import MAX_VALUES, raw_values
from django_sift.console.relevance import moved, sample_text
from django_sift.console.search_preview import title_field
from django_sift.models import RankingRule
from python_sift.exceptions import SiftError
from python_sift.query import ranking_rules as core
from python_sift.schema.index import Index
from python_sift.text.words import words

PREVIEW_SIZE = 10
FOUND_VALUES = 20
ENGINE_ERRORS = (SiftError, ValueError, TypeError)


def field_choices(
    index: type[Index], kinds: Iterable[Kind] = tuple(Kind)
) -> list[tuple[str, str]]:
    kinds = tuple(kinds)
    found = [
        (name, declared.display_label)
        for name, declared in ranking_rules.usable_fields(index).items()
        if ranking_rules.kind_of(declared) in kinds
    ]
    return sorted(found, key=lambda item: item[1].casefold())


class ConditionForm(forms.Form):
    """One condition. The page's script swaps the plain value boxes for what
    suits the field; without it, values are typed one per line."""

    field = forms.ChoiceField(label=gettext_lazy("Field"), required=False)
    op = forms.ChoiceField(
        label=gettext_lazy("Compared"),
        required=False,
        choices=[(op.value, label) for op, label in OPERATOR_LABELS.items()],
    )
    values = forms.CharField(
        label=gettext_lazy("Value"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "cols": 20}),
    )

    def __init__(
        self, *args: Any, choices: list[tuple[str, str]] | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["field"]
        assert isinstance(field, forms.ChoiceField)
        offered = [("", gettext_lazy("Pick a field…")), *(choices or ())]
        chosen = self["field"].value()
        if chosen and chosen not in dict(offered):
            # Gone from the index: kept in view, so it can be replaced.
            offered.append((chosen, chosen))
        field.choices = offered

    def condition(self) -> dict[str, Any] | None:
        """The row as ``RankingRule.conditions`` keeps it, unchecked; None
        for an empty or removed one."""
        data = self.cleaned_data
        if data.get("DELETE") or not data.get("field"):
            return None
        lines = str(data.get("values") or "").splitlines()
        return {"field": data["field"], "op": data["op"], "values": lines}


class BaseConditions(forms.BaseFormSet):
    def __init__(self, *args: Any, index: type[Index], **kwargs: Any) -> None:
        self.index = index
        super().__init__(
            *args,
            prefix="conditions",
            form_kwargs={"choices": field_choices(index)},
            **kwargs,
        )

    def clean(self) -> None:
        for form in self.forms:
            raw = form.condition() if form.is_valid() else None
            if raw is None:
                continue
            try:
                ranking_rules.parse(self.index, raw)
            except ConditionError as exc:
                form.add_error("values", str(exc))
        if not any(self.errors) and not self.conditions():
            raise forms.ValidationError(_("Say which items it moves: pick a field."))

    def conditions(self) -> list[dict[str, Any]]:
        return [raw for form in self.forms if (raw := form.condition()) is not None]


Conditions: Any = forms.formset_factory(
    ConditionForm,
    formset=BaseConditions,
    extra=0,
    can_delete=True,
    max_num=MAX_CONDITIONS,
    validate_max=True,
)


def _line(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    # Typed text is asked about where a saved number is not.
    return ranking_rules.in_full(str(value))


def _initial(conditions: Any) -> list[dict[str, Any]]:
    """The saved conditions as rows; one empty row for a new rule."""
    rows = [
        {
            "field": item.get("field", ""),
            "op": item.get("op", ""),
            "values": "\n".join(
                _line(value) for value in ranking_rules.listed(item.get("values"))
            ),
        }
        for item in ranking_rules.listed(conditions)
        if isinstance(item, dict)
    ]
    return rows or [{}]


class RankingRuleForm(forms.ModelForm):
    enabled = SwitchField(initial=True)
    effect = forms.ChoiceField(
        label=gettext_lazy("These items come"),
        choices=Effect.choices,
        required=False,
        widget=forms.RadioSelect,
    )
    exact = WeightField(
        label=gettext_lazy("Exact strength"),
        required=False,
        help_text=gettext_lazy(
            "Instead of the choices above, which are ×5, ×2, ×0.5 and ×0.2. Above 1 "
            "moves items up, below 1 down."
        ),
    )

    class Meta:
        model = RankingRule
        fields = [
            "query",
            "match_type",
            "when_field",
            "when_value",
            "enabled",
            "active_from",
            "active_until",
            "note",
        ]
        widgets = {
            "active_from": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "active_until": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "match_type": forms.RadioSelect,
        }

    def __init__(self, *args: Any, index: type[Index], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.index = index
        self.instance.index_name = index._meta.name
        effect = ranking_rules.effect_of(self.instance.factor)
        self.initial["effect"] = effect.value if effect else ""
        self.initial["exact"] = None if effect else self.instance.factor
        choices = field_choices(index, [Kind.CHOICE])
        saved = self.instance.when_field
        if saved and saved not in dict(choices):
            choices.append((saved, saved))
        self.fields["when_field"] = forms.ChoiceField(
            label=self.fields["when_field"].label,
            help_text=self.fields["when_field"].help_text,
            required=False,
            choices=[("", gettext_lazy("Wherever the search is")), *choices],
        )
        self.fields["when_value"].widget.attrs["placeholder"] = gettext_lazy(
            "Its value"
        )
        for name in ("active_from", "active_until"):
            moment = self.fields[name]
            assert isinstance(moment, forms.DateTimeField)
            moment.input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"]

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        exact, effect = cleaned.get("exact"), cleaned.get("effect")
        if exact is not None:
            self.instance.factor = exact
        elif effect:
            self.instance.factor = Effect(effect).factor
        elif "exact" not in self.errors:
            self.add_error("effect", _("Say which way these items move."))
        return cleaned

    def add_error(self, field: str | None, error: Any) -> None:
        # The model also checks what this form asks for another way: the
        # factor as an effect, and the conditions as rows that say their own.
        found = getattr(error, "error_dict", None)
        if field is None and found:
            found.pop("conditions", None)
            if "factor" in found:
                found["exact"] = found.pop("factor")
        super().add_error(field, error)

    def _get_validation_exclusions(self) -> set[str]:
        # Set by the page, not by fields of its own, and checked all the same.
        found = super()._get_validation_exclusions()  # ty: ignore[missing-attribute] - ModelForm's hook, absent from its stubs
        return found - {"factor"}


@dataclass
class RuleRow:
    rule: RankingRule
    items: str
    effect: str
    up: bool
    status: str
    problem: str
    where: str
    """The label of the field whose value's pages it's for."""
    url: str


def row_of(
    index: type[Index],
    rule: RankingRule,
    url: str,
    unbuilt: frozenset[str] | None = None,
) -> RuleRow:
    return RuleRow(
        rule,
        ranking_rules.in_words(index, rule.conditions),
        ranking_rules.effect_label(rule.factor),
        rule.factor > 1,
        status_of(rule, timezone.now()),
        ranking_rules.problem(index, rule, unbuilt),
        ranking_rules.field_label(index, rule.when_field),
        url,
    )


def limit_note(can: Capabilities) -> str:
    return ngettext(
        "%(engine)s counts %(count)d rule in one search: the first in the list.",
        "%(engine)s counts at most %(count)d rules in one search: the first in the "
        "list that are for it.",
        can.ranking_rules or 0,
    ) % {"engine": can.engine_names, "count": can.ranking_rules or 0}


class RulesPage(IndexPage):
    """A page that says itself which rules do nothing, and why."""

    tab = "ranking_rules"
    permissions = access.VIEW_RANKING_RULES

    def context(self, request: HttpRequest) -> dict[str, Any]:
        context = super().context(request)
        context["notices"] = [n for n in context["notices"] if n.kind != "rule"]
        return context


class RankingRules(RulesPage):
    template_name = "sift/console/ranking_rules/list.html"
    edit_permissions = access.EDIT_RANKING_RULES

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        can = self.capabilities()
        unbuilt = ranking_rules.unbuilt_fields(self.index)
        rows = [
            row_of(
                self.index, rule, self.host.url("ranking_rule", name, rule.pk), unbuilt
            )
            for rule in RankingRule.objects.filter(index_name=name)
        ]
        active = sum(1 for row in rows if row.status == "active")
        limited = can.ranking_rules is not None and active > can.ranking_rules
        context.update(
            title=_("Move results up or down · %(index)s")
            % {"index": index_title(self.index)},
            rows=rows,
            limit=limit_note(can) if limited else "",
            can_edit=access.has_perm(request, *access.EDIT_RANKING_RULES),
            can_add=bool(field_choices(self.index)),
            new_url=self.host.url("ranking_rule_new", name),
        )
        return self.respond(request, context)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        """Turn a rule on or off, or delete it."""
        here = HttpResponseRedirect(self.host.url("ranking_rules", name))
        pk = request.POST.get("pk", "")
        rule = (
            RankingRule.objects.filter(index_name=name, pk=int(pk)).first()
            if pk.isdecimal()
            else None
        )
        if rule is None:
            messages.error(request, _("That rule isn't there any more."))
            return here
        said = {"rule": rule.described}
        if request.POST.get("action") == "delete":
            rule.delete()
            messages.success(request, _("Deleted “%(rule)s”.") % said)
        elif request.POST.get("action") == "toggle":
            rule.enabled = not rule.enabled
            rule.save(update_fields=["enabled", "updated_at"])
            messages.success(
                request,
                (_("“%(rule)s” is on.") if rule.enabled else _("“%(rule)s” is off."))
                % said,
            )
        return here


class RankingRulePage(RulesPage):
    template_name = "sift/console/ranking_rules/page.html"
    edit_permissions = access.EDIT_RANKING_RULES

    def rule(self, pk: int | None) -> RankingRule:
        name = self.index._meta.name
        if pk is None:
            query = self.request.GET.get("q", "")
            return RankingRule(index_name=name, query=query)
        found = RankingRule.objects.filter(index_name=name, pk=pk).first()
        if found is None:
            raise Http404(f"No ranking rule {pk} for {name}.")
        return found

    def get(
        self, request: HttpRequest, name: str, pk: int | None = None
    ) -> HttpResponse:
        rule = self.rule(pk)
        form = RankingRuleForm(instance=rule, index=self.index)
        conditions = Conditions(index=self.index, initial=_initial(rule.conditions))
        return self._page(request, form, conditions)

    def post(
        self, request: HttpRequest, name: str, pk: int | None = None
    ) -> HttpResponse:
        rule = self.rule(pk)
        if request.POST.get("action") == "delete" and rule.pk:
            described = rule.described
            rule.delete()
            messages.success(request, _("Deleted “%(rule)s”.") % {"rule": described})
            return HttpResponseRedirect(self.host.url("ranking_rules", name))
        conditions = Conditions(request.POST, index=self.index)
        if conditions.is_valid():
            rule.conditions = conditions.conditions()
        form = RankingRuleForm(request.POST, instance=rule, index=self.index)
        if form.is_valid() and conditions.is_valid():
            saved = form.save()
            messages.success(
                request, _("Saved “%(rule)s”.") % {"rule": saved.described}
            )
            return HttpResponseRedirect(self.host.url("ranking_rule", name, saved.pk))
        return self._page(request, form, conditions)

    def _page(
        self, request: HttpRequest, form: RankingRuleForm, conditions: Any
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        saved = (
            RankingRule.objects.filter(pk=form.instance.pk).first()
            if form.instance.pk
            else None
        )
        url = self.host.url("ranking_rules", name)
        row = row_of(self.index, saved, url) if saved is not None else None
        heading = row.items if row is not None else _("New rule")
        context["crumbs"][-1]["url"] = url
        context["crumbs"].append({"label": heading, "url": ""})
        context.update(
            title=f"{heading} · {index_title(self.index)}",
            form=form,
            conditions=conditions,
            row=row,
            status=row.status if row is not None else "",
            fields=editor_data(self.index),
            max_conditions=MAX_CONDITIONS,
            exact_open=bool(form["exact"].value() or form["exact"].errors),
            can_edit=access.has_perm(request, *access.EDIT_RANKING_RULES),
            list_url=url,
            sample=(form["query"].value() or "").strip()
            or sample_text(self.index, request),
            preview_url=self.host.url("ranking_rule_preview", name),
            values_url=self.host.url("ranking_rule_values", name),
        )
        return self.respond(request, context)


def editor_data(index: type[Index]) -> str:
    """What the page's script needs: each field's kind, and the ways of
    comparing each kind."""
    return json.dumps(
        {
            "fields": {
                name: ranking_rules.kind_of(declared)
                for name, declared in ranking_rules.usable_fields(index).items()
            },
            "operators": {
                kind: [[op.value, str(OPERATOR_LABELS[op])] for op in ops]
                for kind, ops in OPERATORS.items()
            },
            "days": Operator.LAST_DAYS,
        }
    )


def draft_of(
    index: type[Index], form: RankingRuleForm, conditions: Any
) -> SavedRule | str:
    """The rule as the page stands, or what it still needs."""
    if not conditions.is_valid():
        for row in conditions.forms:
            if row.errors:
                return str(next(iter(row.errors.values()))[0])
        return _("Pick a field to see which results it moves.")
    form.instance.conditions = conditions.conditions()
    form.is_valid()
    for name in ("effect", "exact", "when_field", "when_value"):
        if name in form.errors:
            return str(form.errors[name][0])
    draft = replace(ScheduledRankingRule.of(form.instance), pk=None)
    try:
        return draft.rule(index)
    except ConditionError as exc:
        return str(exc)


def preview(
    index: type[Index],
    request: HttpRequest,
    pk: int | None,
    draft: SavedRule | str,
    text: str,
) -> dict[str, Any]:
    """The first results for ``text`` without the rule and with ``draft``,
    each marked with how far it moved. A rule for a value's pages is tried
    on that value's pages."""
    search = console_search(index, request).cache(False).page(1, size=PREVIEW_SIZE)
    if text:
        search = search.query(text)
    found: dict[str, Any] = {"text": text}
    rule = draft if isinstance(draft, SavedRule) else None
    if rule is None:
        found["needs"] = draft
    elif rule.when is not None:
        name, value = rule.when
        search = search.filter(ranking_rules.usable_fields(index)[name] == value)
        found["when"] = f"{ranking_rules.field_label(index, name)}: {value}"
    try:
        with rewrites.trying_ranking_rule(index._meta.name, pk, None):
            before = search.execute()
        found["before"] = _listed(index, before)
        if rule is None:
            return found
        stored, backend = search.stored_index(), search.get_backend()
        if core.problem(stored, backend, rule):
            problem = _("The search engine can't move results by this.")
            return {**found, "problem": problem}
        if core.problem(stored, backend, rule, search.spec):
            problem = _("This field differs per visitor, so it can't be tried here.")
            return {**found, "problem": problem}
        found["applies"] = bool(core.applying(search.spec, [rule], stored))
        found["words"] = " ".join(words(rule.query))
        matching = search.query(None).filter(rule.condition).without_rewrites()
        found["matching"] = matching.page(1, size=1).execute().total
        with rewrites.trying_ranking_rule(index._meta.name, pk, rule):
            after = search.execute()
            if found["applies"] and rule not in rewrites.applying_ranking_rules(search):
                found["problem"] = limit_note(capabilities.of_index(index))
    except Exception as exc:  # noqa: BLE001 - said on the page that can mend it
        return {**found, "error": f"{type(exc).__name__}: {exc}"}
    moves = ranking_rules.moves(search, rule)
    found["before"] = _listed(index, before, moves)
    found["after"] = _listed(index, after, moves)
    moved(found["before"], found["after"])
    kept = {hit["id"] for hit in found["after"]["hits"]}
    for hit in found["before"]["hits"]:
        hit["gone"] = hit["id"] not in kept
    found["moves"] = [h["id"] for h in found["before"]["hits"]] != [
        h["id"] for h in found["after"]["hits"]
    ]
    return found


def _listed(
    index: type[Index],
    results: Any,
    moves: Callable[[Any], bool] = lambda data: False,
) -> dict[str, Any]:
    title = title_field(index)
    return {
        "total": results.total,
        "hits": [
            {
                "id": hit.id,
                "title": str((title and hit.doc._data.get(title)) or hit.id),
                "matches": moves(hit.doc._data),
            }
            for hit in results.hits
        ],
    }


class RankingRulePreview(IndexPage):
    """The rule page's results without and with the rule as its fields
    stand: an HTML fragment."""

    tab = "ranking_rules"
    template_name = "sift/console/ranking_rules/preview.html"
    permissions = access.VIEW_RANKING_RULES

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        pk = request.POST.get("pk", "")
        form = RankingRuleForm(request.POST, index=self.index)
        conditions = Conditions(request.POST, index=self.index)
        found = preview(
            self.index,
            request,
            int(pk) if pk.isdecimal() else None,
            draft_of(self.index, form, conditions),
            request.POST.get("try", "").strip()[:200],
        )
        return TemplateResponse(request, self.template_name, {"preview": found})


class RankingRuleValues(IndexPage):
    """``?field=&q=``: a field's real values with their counts, most common
    first, as JSON. ``complete`` says they're all there, so the page needn't
    ask again as more is typed."""

    tab = "ranking_rules"
    permissions = access.VIEW_RANKING_RULES

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        field = request.GET.get("field", "")
        declared = ranking_rules.usable_fields(self.index).get(field)
        if declared is None or ranking_rules.kind_of(declared) is not Kind.CHOICE:
            return JsonResponse({"error": "Not a field with values."}, status=400)
        text = request.GET.get("q", "").strip()[:100]
        try:
            if text and declared.facetable:
                found = console_search(self.index, request).facet_values(
                    declared, text, size=FOUND_VALUES
                )
                values = [(str(bucket.value), bucket.count) for bucket in found]
                complete = False
            else:
                backend = self.index._meta.backends[0]
                values, _source = raw_values(self.index, request, field, backend)
                complete = len(values) < MAX_VALUES
        except (*ENGINE_ERRORS, NotImplementedError) as exc:
            return JsonResponse({"error": str(exc)}, status=502)
        return JsonResponse(
            {
                "values": [{"value": v, "count": n} for v, n in values],
                "complete": complete,
            }
        )
