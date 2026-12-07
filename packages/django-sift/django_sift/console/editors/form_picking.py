"""The search page builder's choice, per nested field, of whether ticked
facet values must hold for one element together (a red M variant)."""

from typing import Any

from django import forms
from django.utils.translation import gettext as _

from django_sift.configuration import changes
from django_sift.forms.managed import ManagedForm

CHOICES = {"": None, "together": True, "apart": False}


class PickingEditor:
    """A choice per nested field the page has two or more facets on; none
    when it has no such field, and the builder leaves the section out."""

    def __init__(self, managed: ManagedForm, data: Any = None) -> None:
        self.managed = managed
        self.pickings = changes.pickings(managed)
        self.form = forms.Form(data, prefix="picking")
        for picking in self.pickings:
            default = (
                _("Default (within one element)")
                if picking.default
                else _("Default (each facet on its own)")
            )
            self.form.fields[picking.field] = forms.ChoiceField(
                label=picking.field,
                required=False,
                choices=[
                    ("", default),
                    ("together", _("Within one element")),
                    ("apart", _("Each facet on its own")),
                ],
                initial=next(
                    key for key, value in CHOICES.items() if value == picking.chosen
                ),
                widget=forms.RadioSelect,
            )

    def __bool__(self) -> bool:
        return bool(self.pickings)

    def is_valid(self) -> bool:
        return self.form.is_valid()

    def chosen(self) -> dict[str, bool | None]:
        return {
            name: CHOICES[self.form.cleaned_data.get(name) or ""]
            for name in self.form.fields
        }

    def save(self) -> None:
        changes.save_picking(self.managed, self.chosen())

    def tried(self) -> dict[str, bool]:
        """The choices as they stand, saved or not: what the preview uses."""
        return {
            name: together
            for name, together in self.chosen().items()
            if together is not None
        }
