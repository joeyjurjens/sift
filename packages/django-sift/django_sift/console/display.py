"""How a field's values look on search pages: a label and a colour per
value, set on the field's page. Presentation only, so it applies at once
and every search page showing the field shows it the same way.

The rows are the values a facet of the field shows: its value groups,
then the values in no group, most common first, then any other value
something is set for.
"""

import logging
from typing import Any

from django import forms
from django.forms import formset_factory
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.admin.value_groups import raw_values
from sift.grouping import Grouping
from sift.index import Index

logger = logging.getLogger(__name__)

MAX_ROWS = 60
NO_COLOUR = "#888888"


class DisplayForm(forms.Form):
    value = forms.CharField(required=False, max_length=200)
    label = forms.CharField(required=False, max_length=100)
    coloured = forms.BooleanField(required=False)
    swatch = forms.RegexField(
        required=False,
        regex=r"^#[0-9a-fA-F]{6}$",
        error_messages={"invalid": _("A colour like #1e40af.")},
        widget=forms.TextInput(attrs={"type": "color"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        value = self.initial.get("value")
        if value:
            self.fields["value"].widget = forms.HiddenInput()
            self.fields["label"].widget.attrs["placeholder"] = value
        self.fields["label"].widget.attrs["aria-label"] = (
            _("How “%(value)s” is shown") % {"value": value}
            if value
            else _("How the new value is shown")
        )
        self.fields["value"].widget.attrs["aria-label"] = _("Another value")
        self.fields["value"].widget.attrs["placeholder"] = _("Another value, e.g. teal")
        self.fields["coloured"].widget.attrs["aria-label"] = (
            _("Show “%(value)s” with a colour") % {"value": value}
            if value
            else _("Show the new value with a colour")
        )
        self.fields["swatch"].widget.attrs["aria-label"] = (
            _("Colour of “%(value)s”") % {"value": value}
            if value
            else _("Colour of the new value")
        )


DisplayFormSet = formset_factory(DisplayForm, extra=1, max_num=MAX_ROWS * 3)


def rows(
    index: type[Index], name: str, groups: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The initial rows: what a facet of the field shows, with what's set."""
    shown = configuration.value_display(index._meta.name, name)
    grouping = Grouping.from_json(groups) if groups else None
    counts: dict[str, int] = {}
    grouped: set[str] = set()
    for group in groups:
        counts[str(group["label"])] = 0
        grouped.add(str(group["label"]))
    for value, count in _values(index, name):
        label = grouping.group_of(value) if grouping else None
        key = label or value
        if label is None and len(counts) >= MAX_ROWS:
            continue
        counts[key] = counts.get(key, 0) + count
    for value in shown:
        counts.setdefault(value, -1)
    return [
        {
            "value": value,
            "count": count if count >= 0 else None,
            "group": value in grouped,
            "label": shown.get(value, ("", ""))[0],
            "coloured": bool(shown.get(value, ("", ""))[1]),
            "swatch": shown.get(value, ("", ""))[1] or NO_COLOUR,
        }
        for value, count in counts.items()
    ]


def _values(index: type[Index], name: str) -> list[tuple[str, int]]:
    declared = index.get_fields().get(name)
    if declared is None or not declared.facetable:
        return []  # not counted by the engine; reading documents is too slow here
    try:
        values, _source = raw_values(index, name, index._meta.backends[0])
    except Exception:  # noqa: BLE001 - an engine that's down shouldn't break the page
        logger.warning("Couldn't read %s's values.", name, exc_info=True)
        return []
    return values


def submitted(formset: Any) -> dict[str, tuple[str, str]]:
    """``value → (label, swatch)`` from a valid formset."""
    result: dict[str, tuple[str, str]] = {}
    for form in formset.forms:
        data = form.cleaned_data
        value = (data.get("value") or "").strip()
        if value:
            result[value] = (
                data.get("label") or "",
                data.get("swatch") or NO_COLOUR if data.get("coloured") else "",
            )
    return result
