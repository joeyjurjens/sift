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
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.configuration.looks import KINDS, SOURCES
from django_sift.console.previews.value_groups import raw_values
from sift.display.grouping import Grouping
from sift.display.looks import first
from sift.schema.index import Index

logger = logging.getLogger(__name__)

MAX_ROWS = 60
NO_COLOUR = "#888888"


class DisplayForm(forms.Form):
    """One value's row: a column per kind of look (``django_sift.configuration.looks``).
    Colours get a box to say whether there is one: a colour input can't be
    empty."""

    value = forms.CharField(required=False, max_length=200)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        value = self.initial.get("value")
        if value:
            self.fields["value"].widget = forms.HiddenInput()
        else:
            self.fields["value"].widget.attrs.update(
                {
                    "aria-label": _("Another value"),
                    "placeholder": _("Another value, e.g. teal"),
                }
            )
        named = value or _("the new value")
        for kind in KINDS.values():
            attrs = {
                "aria-label": f"{kind.title} · {named}",
                "placeholder": value
                if kind.name == "label" and value
                else kind.placeholder,
            }
            if kind.input_type == "color":
                self.fields[f"has_{kind.name}"] = forms.BooleanField(
                    required=False,
                    widget=forms.CheckboxInput(
                        attrs={
                            "aria-label": _("%(kind)s for %(value)s")
                            % {"kind": kind.title, "value": named}
                        }
                    ),
                )
                attrs.pop("placeholder")
            self.fields[kind.name] = forms.CharField(
                required=False,
                max_length=kind.max_length,
                widget=forms.TextInput(attrs={**attrs, "type": kind.input_type}),
            )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        for kind in KINDS.values():
            if f"has_{kind.name}" in self.fields and not data.get(f"has_{kind.name}"):
                data[kind.name] = ""
                continue
            try:
                data[kind.name] = kind.clean(data.get(kind.name) or "")
            except forms.ValidationError as exc:
                self.add_error(kind.name, exc)
        return data

    def cells(self) -> list[dict[str, Any]]:
        """The row's inputs, a cell per kind, for the template."""
        return [
            {
                "kind": kind,
                "toggle": self[f"has_{kind.name}"]
                if f"has_{kind.name}" in self.fields
                else None,
                "input": self[kind.name],
                "derived": self.initial.get("derived", {}).get(kind.name),
            }
            for kind in KINDS.values()
        ]


class SourcesForm(forms.Form):
    """Which look sources the field uses: looks worked out for every value."""

    sources = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        choices=[(source.name, source.title) for source in SOURCES.values()],
    )


DisplayFormSet = formset_factory(DisplayForm, extra=1, max_num=MAX_ROWS * 3)


def rows(
    index: type[Index],
    request: HttpRequest,
    name: str,
    groups: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The initial rows: what a facet of the field shows, with its looks."""
    set_ = configuration.value_looks(index._meta.name, name)
    grouping = Grouping.from_json(groups) if groups else None
    counts: dict[str, int] = {}
    grouped: set[str] = set()
    for group in groups:
        counts[str(group["label"])] = 0
        grouped.add(str(group["label"]))
    for value, count in _values(index, request, name):
        label = grouping.group_of(value) if grouping else None
        key = label or value
        if label is None and len(counts) >= MAX_ROWS:
            continue
        counts[key] = counts.get(key, 0) + count
    for values in set_.values():
        for value in values:
            counts.setdefault(value, -1)
    worked_out = [
        SOURCES[source].look()
        for source in configuration.look_sources(index._meta.name, name)
        if source in SOURCES
    ]
    found = []
    for value, count in counts.items():
        row: dict[str, Any] = {
            "value": value,
            "count": count if count >= 0 else None,
            "group": value in grouped,
            # What the field's sources give it, shown where nothing is set by hand.
            "derived": {
                kind: first(worked_out, kind, value)
                for kind in KINDS
                if first(worked_out, kind, value) is not None
            },
        }
        for kind in KINDS.values():
            data = set_.get(kind.name, {}).get(value, "")
            if kind.input_type == "color":
                row[f"has_{kind.name}"] = bool(data)
                data = data or NO_COLOUR
            row[kind.name] = data
        found.append(row)
    return found


def _values(
    index: type[Index], request: HttpRequest, name: str
) -> list[tuple[str, int]]:
    declared = index.get_fields().get(name)
    if declared is None or not declared.facetable:
        return []  # not counted by the engine; reading documents is too slow here
    try:
        values, _source = raw_values(index, request, name, index._meta.backends[0])
    except Exception:  # noqa: BLE001 - an engine that's down shouldn't break the page
        logger.warning("Couldn't read %s's values.", name, exc_info=True)
        return []
    return values


def submitted(formset: Any) -> dict[str, dict[str, str]]:
    """``kind → value → data`` from a valid formset."""
    result: dict[str, dict[str, str]] = {kind: {} for kind in KINDS}
    for form in formset.forms:
        data = form.cleaned_data
        value = (data.get("value") or "").strip()
        if value:
            for kind in KINDS:
                result[kind][value] = data.get(kind) or ""
    return result


EXAMPLES = 3
"""Values shown as a source's example on its card."""


def source_cards(sources: Any, rows_: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The look sources as cards: what each does and what it would give this
    field's own values, so the choice is made seeing it."""
    chosen = set(sources["sources"].value() or [])
    cards = []
    for choice in sources["sources"]:
        source = SOURCES[choice.data["value"]]
        look = source.look()
        examples = []
        for row in rows_:
            value = row.get("value")
            found = look.of(value) if value else None
            if found is not None:
                examples.append({"value": value, "look": found})
            if len(examples) == EXAMPLES:
                break
        cards.append(
            {
                "choice": choice,
                "source": source,
                "checked": source.name in chosen,
                "examples": examples,
            }
        )
    return cards


def preview(
    index: type[Index],
    request: HttpRequest,
    name: str,
    formset: Any,
    sources: list[str],
) -> dict[str, Any]:
    """The field's facet as visitors see it with the looks on its page as
    they stand, saved or not. ``formset`` must be valid."""
    looks = [
        KINDS[kind].look(values)
        for kind, values in submitted(formset).items()
        if kind in KINDS and any(values.values())
    ]
    looks += [SOURCES[source].look() for source in sources if source in SOURCES]
    return facet_preview(index, request, name, looks)


def saved_preview(
    index: type[Index], request: HttpRequest, name: str
) -> dict[str, Any]:
    """The field's facet as visitors see it now."""
    return facet_preview(
        index, request, name, list(configuration.stored_looks(index._meta.name, name))
    )


def facet_preview(
    index: type[Index], request: HttpRequest, name: str, looks: list[Any]
) -> dict[str, Any]:
    """The index's default form's facet for ``name`` (its widget, real
    values and counts) with ``looks``."""
    from django.http import QueryDict

    from django_sift import managed_forms
    from django_sift.console.base import console_search
    from django_sift.forms import FacetField

    form_class = managed_forms.default_form(index)
    base = form_class.base_fields.get(name)
    if not isinstance(base, FacetField):
        return {"missing": True}
    form = form_class(data=QueryDict())
    field = form.fields[name]
    assert isinstance(field, FacetField)
    # From the code's param, so looks taken away on the page don't come back.
    field.param = base.param.with_looks(*looks)
    field.hide_empty = False
    try:
        results = form.get_search(console_search(index, request)).cache(False).execute()
    except Exception as exc:  # noqa: BLE001 - shown in the preview
        return {"error": f"{type(exc).__name__}: {exc}"}
    form.update_from(results)
    return {"html": form[name].as_field_group()}
