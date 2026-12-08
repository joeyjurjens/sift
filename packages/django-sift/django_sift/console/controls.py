"""Form controls the console's pages share: Yes | No for a yes/no setting,
and a weight, shown and typed the same way on every page."""

from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

YES, NO = "yes", "no"


def on(value: Any) -> bool:
    return value in (True, YES)


class Switch(forms.Widget):
    """A yes/no setting as two joined buttons, Yes | No, posting ``yes`` or
    ``no``. They're radios underneath, so the keyboard, screen readers and
    forms treat them as any choice. The row's label names the pair: give
    it the id ``<id>_label``.

    A missing value reads as "no" while a posted empty value is kept as it
    came, so a choice field can still tell "keep the default" (``""``)
    from "no"."""

    template_name = "sift/console/yes_no.html"

    def format_value(self, value: Any) -> str | None:
        if value in (None, ""):
            return None
        return YES if on(value) else NO

    def get_context(
        self, name: str, value: Any, attrs: dict[str, Any] | None
    ) -> dict[str, Any]:
        context = super().get_context(name, value, attrs)
        widget = context["widget"]
        base = widget["attrs"].get("id") or name
        widget["options"] = [
            {"value": YES, "label": _("Yes"), "id": f"{base}_yes"},
            {"value": NO, "label": _("No"), "id": f"{base}_no"},
        ]
        return context

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        return data.get(name, NO)

    def value_omitted_from_data(self, data: Any, files: Any, name: str) -> bool:
        return False

    def id_for_label(self, id_: str) -> str:
        # The pair is named by aria-labelledby, not by a <label for>.
        return ""


class WeightInput(forms.TextInput):
    """A weight as plain text, ``1`` or ``1.5``, whatever the browser's or
    the site's language: number inputs show decimals in the browser's
    locale ("1,0"), which mixed with whole numbers ("3") reads as two
    different things."""

    input_type = "text"

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        super().__init__(
            {
                "inputmode": "decimal",
                "autocomplete": "off",
                "size": 4,
                "data-sift-weight": "",
                **(attrs or {}),
            }
        )

    def format_value(self, value: Any) -> str | None:
        if value in (None, ""):
            return None
        try:
            return f"{float(str(value).replace(',', '.')):g}"
        except ValueError:
            return str(value)


class WeightField(forms.FloatField):
    """A weight, ``×1.5``: a decimal comma is taken too."""

    widget = WeightInput

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault(
            "error_messages", {"invalid": _("A weight is a number, e.g. 2 or 1.5.")}
        )
        super().__init__(**kwargs)

    def to_python(self, value: Any) -> float | None:
        if isinstance(value, str):
            value = value.strip().removeprefix("×").replace(",", ".")
        return super().to_python(value)

    def widget_attrs(self, widget: forms.Widget) -> dict[str, Any]:
        # A text input: no min, max or step attributes, which would make
        # the browser check it as a number in its own locale.
        return {}


class SwitchField(forms.BooleanField):
    """A setting that's on or off, shown as Yes | No."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("required", False)
        kwargs.setdefault("widget", Switch)
        super().__init__(**kwargs)

    def to_python(self, value: Any) -> bool:
        return on(value)
