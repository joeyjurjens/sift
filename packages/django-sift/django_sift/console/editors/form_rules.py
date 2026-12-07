"""The builder's rules: entries of a search page adjusted where a value is
picked or the page is about it (``models.FormRule``), edited as rows
beside the page's entries and previewed with them."""

from collections.abc import Sequence
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.configuration import changes
from django_sift.forms.managed import ManagedForm
from django_sift.models import FormRule

EXTRA = 2
"""Empty rows offered for new rules."""


class RuleForm(forms.Form):
    when = forms.CharField(
        label=_("When"),
        max_length=100,
        required=False,
        help_text=_(
            "An entry of the page, e.g. “category”, or a name the page's URL gives it."
        ),
    )
    equals = forms.CharField(
        label=_("is"),
        max_length=200,
        required=False,
        help_text=_("The value, as stored, e.g. “travel”."),
    )
    name = forms.ChoiceField(
        label=_("then"), required=False, help_text=_("The entry it changes.")
    )
    show = forms.ChoiceField(
        label=_("show"),
        required=False,
        choices=[("", _("as elsewhere")), *FormRule.Show.choices],
        help_text=_("Show or hide it where the rule applies."),
    )
    position = forms.IntegerField(
        label=_("position"),
        required=False,
        help_text=_("Its place there, lowest first; entries are 10, 20, 30, …"),
    )
    label = forms.CharField(
        label=_("label"),
        max_length=100,
        required=False,
        help_text=_("Its heading there, e.g. “Shoe size”."),
    )
    facet_size = forms.IntegerField(
        label=_("values"),
        min_value=1,
        required=False,
        help_text=_("How many values it lists there."),
    )
    delete = forms.BooleanField(
        label=_("remove"), required=False, help_text=_("Drop the rule on saving.")
    )

    def __init__(
        self, *args: Any, names: Sequence[tuple[str, str]] = (), **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        name = self.fields["name"]
        assert isinstance(name, forms.ChoiceField)
        name.choices = names

    def entry(self) -> configuration.FormRuleEntry | None:
        """The rule, once valid; None for an empty or removed row."""
        data = self.cleaned_data
        if data.get("delete") or not (data.get("when") or data.get("name")):
            return None
        return configuration.FormRuleEntry(
            when=data["when"].strip(),
            equals=data["equals"].strip(),
            name=data["name"],
            show=data["show"],
            position=data["position"],
            label=data["label"],
            facet_size=data["facet_size"],
        )


class RuleEditor(forms.BaseFormSet):
    """The page's rules as rows, saved and previewed whole, with empty rows
    for new ones."""

    form = RuleForm
    extra = EXTRA
    min_num = 0
    max_num = 1000
    absolute_max = 1000
    validate_min = False
    validate_max = False
    can_order = False
    can_delete = False
    can_delete_extra = False
    renderer = None

    def __init__(self, managed: ManagedForm, data: Any = None) -> None:
        self.managed = managed
        self.names = changes.entry_names(managed)
        locked = set(getattr(managed.meta, "locked", ()))
        super().__init__(
            data,
            prefix="rules",
            initial=[
                {
                    "when": rule.when,
                    "equals": rule.equals,
                    "name": rule.name,
                    "show": rule.show,
                    "position": rule.position,
                    "label": rule.label,
                    "facet_size": rule.facet_size,
                }
                for rule in FormRule.objects.filter(form=managed.key)
            ],
            form_kwargs={
                "names": [
                    ("", "—"),
                    *((n, n) for n in self.names if n not in locked),
                ]
            },
        )

    def clean(self) -> None:
        for row in self.forms:
            rule = row.entry() if row.is_valid() else None
            if rule is None:
                continue
            try:
                changes.check_rule(self.managed, rule, self.names)
            except changes.ChangeError as exc:
                row.add_error(None, str(exc))

    def rules(self) -> list[configuration.FormRuleEntry]:
        return [rule for row in self.forms if (rule := row.entry()) is not None]

    def save(self) -> None:
        changes.save_rules(self.managed, self.rules())

    def tried(self) -> tuple[configuration.FormRuleEntry, ...]:
        """The rules as they stand, saved or not: what the preview applies."""
        return tuple(self.rules())
