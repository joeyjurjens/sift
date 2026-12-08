"""How a keyword field's values are cleaned before they're stored and
compared (its normalizer), chosen as switches, and what that makes of the
field's own values and of what a visitor types.

Each switch is a normalizer step: capitals (``lowercase``), accents
(``asciifolding``), extra spaces (``trim`` and ``collapse_spaces``) and
characters left out (``Remove``).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from django_sift.console.controls import SwitchField, on
from python_sift.text.normalizers import Normalizer, Remove, Step

MAX_CHARACTERS = 40
DEFAULT_CHARACTERS = " -/."
"""What "These characters" offers before anything is typed: the
separators codes are most often written with."""


class CleaningForm(forms.Form):
    lowercase = SwitchField(
        label=_("Capitals"), help_text=_("“AB” and “ab” are the same.")
    )
    accents = SwitchField(label=_("Accents"), help_text=_("“é” and “e” are the same."))
    spaces = SwitchField(
        label=_("Extra spaces"),
        help_text=_("Spaces at either end, and several in a row, count as one."),
    )
    remove = SwitchField(
        label=_("These characters"),
        help_text=_("Left out, so “AB-12/3” and “AB123” are the same."),
    )
    characters = forms.CharField(
        label=_("Characters to leave out"),
        required=False,
        strip=False,
        max_length=MAX_CHARACTERS,
        help_text=_("Each character typed here, a space too."),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("prefix", "clean")
        super().__init__(*args, **kwargs)
        self.fields["characters"].widget.attrs.update(
            {"spellcheck": "false", "autocomplete": "off", "size": 8}
        )

    @property
    def removing(self) -> bool:
        """Whether "These characters" is on, as shown."""
        return on(self["remove"].value())

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("remove") and not data.get("characters"):
            self.add_error("characters", _("Type the characters to leave out."))
        return data

    def normalizer(self) -> Normalizer | None:
        """The steps switched on, in the order they apply; ``None`` for none."""
        return _normalizer(self.cleaned_data)

    def shown(self) -> Normalizer | None:
        """The steps as the page shows them: posted, else the initial ones."""
        if self.is_bound:
            return self.normalizer() if self.is_valid() else None
        return _normalizer(self.initial)

    @staticmethod
    def initial_of(normalizer: Normalizer | None) -> dict[str, Any]:
        """The switches for ``normalizer``'s steps."""
        steps = normalizer.steps if normalizer is not None else ()
        removed = "".join(step.characters for step in steps if isinstance(step, Remove))
        return {
            "lowercase": "lowercase" in steps,
            "accents": "asciifolding" in steps,
            "spaces": "trim" in steps or "collapse_spaces" in steps,
            "remove": bool(removed),
            "characters": removed or DEFAULT_CHARACTERS,
        }


def _normalizer(data: Mapping[str, Any]) -> Normalizer | None:
    steps: list[Step] = []
    if data.get("lowercase"):
        steps.append("lowercase")
    if data.get("accents"):
        steps.append("asciifolding")
    if data.get("remove") and data.get("characters"):
        steps.append(Remove(data["characters"]))
    if data.get("spaces"):
        steps += ["trim", "collapse_spaces"]
    return Normalizer(*steps) if steps else None


@dataclass
class Cleaned:
    value: str
    stored: str
    finds: str = ""
    """With something typed: ``"equal"``, ``"start"`` or ``""``."""


@dataclass
class Preview:
    rows: list[Cleaned] = field(default_factory=list)
    typed: str = ""
    searched: str = ""
    """What's typed, cleaned as the values are."""


def preview(
    normalizer: Normalizer | None, values: list[str], typed: str = ""
) -> Preview:
    def clean(text: str) -> str:
        return normalizer(text) if normalizer is not None else text

    typed = typed.strip()[:200]
    searched = clean(typed) if typed else ""
    rows = []
    for value in values:
        stored = clean(value)
        finds = ""
        if searched and stored == searched:
            finds = "equal"
        elif searched and stored.startswith(searched):
            finds = "start"
        rows.append(Cleaned(value, stored, finds))
    return Preview(rows, typed, searched)
