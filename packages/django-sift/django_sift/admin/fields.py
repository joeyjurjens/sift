"""Admin for index configuration: field settings and added fields.

Both are edited against the code: the forms only offer indexes, fields and
attribute sources the code declares, and show what the code says next to
each override.
"""

import re
from typing import Any

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.models import AddedField, FieldSetting
from sift.registry import registry

FLAGS = ("searchable", "filterable", "facetable", "sortable")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def index_choices() -> list[tuple[str, str]]:
    return [
        (index._meta.name, index._meta.name)
        for index in sorted(registry, key=lambda i: i._meta.name)
    ]


def _index_named(name: str | None) -> Any:
    return registry.get(name) if name and name in registry else None


def _bound_value(form: forms.ModelForm, name: str) -> str | None:
    if form.is_bound:
        return form.data.get(form.add_prefix(name))
    return form.initial.get(name) or getattr(form.instance, name, None)


class FieldSettingForm(forms.ModelForm):
    index_name = forms.ChoiceField(
        label=_("Index"),
        choices=index_choices,
        help_text=_("The search index the field belongs to."),
    )

    class Meta:
        model = FieldSetting
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        index = _index_named(_bound_value(self, "index_name"))
        declared = (
            index._fields.get(_bound_value(self, "field_name") or "") if index else None
        )
        if declared is None:
            return
        # Show what the code says, so an override is a visible choice.
        defaults = configuration.code_defaults(declared)
        for flag in FLAGS:
            code = _("yes") if defaults[flag] else _("no")
            self.fields[flag].widget = forms.Select(
                choices=[
                    ("unknown", _("Code default (%(value)s)") % {"value": code}),
                    ("true", _("Yes")),
                    ("false", _("No")),
                ]
            )
        if defaults["boost"] is not None:
            self.fields["boost"].widget.attrs["placeholder"] = defaults["boost"]
        else:
            self.fields["boost"].disabled = True
            self.fields["boost"].help_text = _("Only text fields have a boost.")
        self.fields["label"].widget.attrs["placeholder"] = (
            defaults["label"] or declared.name
        )
        if defaults["language"]:
            self.fields["language"].help_text = _(
                "The code says %(language)s. Empty keeps it."
            ) % {"language": defaults["language"]}

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        index = _index_named(cleaned.get("index_name"))
        name = cleaned.get("field_name") or ""
        if index is None:
            return cleaned
        if name not in index._fields:
            self.add_error(
                "field_name",
                _("%(index)s has no field %(field)s; its fields: %(fields)s.")
                % {
                    "index": index._meta.name,
                    "field": name,
                    "fields": ", ".join(index._fields),
                },
            )
        return cleaned


@admin.register(FieldSetting)
class FieldSettingAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited on each index's Fields tab; reachable from there for engine options.
        return False

    form = FieldSettingForm
    list_display = [
        "index_name",
        "field_name",
        "overrides",
        "position",
        "in_form",
        "updated_at",
    ]
    list_filter = ["index_name", "in_form"]
    search_fields = ["index_name", "field_name", "label"]
    fieldsets = [
        (None, {"fields": ["index_name", "field_name", "label"]}),
        (_("How the field is used"), {"fields": [*FLAGS, "boost", "language"]}),
        (_("Search forms"), {"fields": ["in_form", "position", "facet_size"]}),
        (_("For experts"), {"fields": ["options"], "classes": ["collapse"]}),
    ]

    @admin.display(description=_("overrides"))
    def overrides(self, obj: FieldSetting) -> str:
        parts = [
            f"{flag}={'yes' if getattr(obj, flag) else 'no'}"
            for flag in FLAGS
            if getattr(obj, flag) is not None
        ]
        if obj.boost is not None:
            parts.append(f"boost={obj.boost:g}")
        if obj.language:
            parts.append(f"language={obj.language}")
        return ", ".join(parts) or "—"

    def save_model(
        self, request: HttpRequest, obj: FieldSetting, form: Any, change: bool
    ) -> None:
        index = _index_named(obj.index_name)
        declared = index._fields.get(obj.field_name) if index else None
        if declared is not None:
            # What the code says now, to notice when it changes under this.
            obj.code_defaults = configuration.code_defaults(declared)
        super().save_model(request, obj, form, change)


class AddedFieldForm(forms.ModelForm):
    index_name = forms.ChoiceField(
        label=_("Index"),
        choices=index_choices,
        help_text=_("The search index the field is added to."),
    )

    class Meta:
        model = AddedField
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        index = _index_named(_bound_value(self, "index_name"))
        sources = (
            sorted(index._attributes)
            if index
            else sorted({name for indexed in registry for name in indexed._attributes})
        )
        self.fields["source"] = forms.ChoiceField(
            label=_("Attribute source"),
            choices=[(name, name) for name in sources],
            help_text=_(
                "Where the values come from: one of the index's attribute sources, "
                "declared in its code (e.g. a JSON field or an attribute table)."
            ),
        )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        index = _index_named(cleaned.get("index_name"))
        name = cleaned.get("name") or ""
        if name and not _NAME.match(name):
            self.add_error(
                "name",
                _(
                    "Use lowercase letters, digits and underscores, starting with a letter."
                ),
            )
        if index is None:
            return cleaned
        if name in index._fields:
            self.add_error("name", _("The code already has a field with this name."))
        if cleaned.get("source") and cleaned["source"] not in index._attributes:
            self.add_error(
                "source",
                _("%(index)s has no attribute source %(source)s.")
                % {"index": index._meta.name, "source": cleaned["source"]},
            )
        if cleaned.get("many") and cleaned.get("sortable"):
            self.add_error(
                "sortable", _("Fields with several values can't be sorted on.")
            )
        return cleaned


@admin.register(AddedField)
class AddedFieldAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited on each index's Fields tab; reachable from there for engine options.
        return False

    form = AddedFieldForm
    list_display = [
        "index_name",
        "name",
        "label",
        "source",
        "key",
        "type",
        "many",
        "enabled",
    ]
    list_filter = ["index_name", "enabled", "type"]
    search_fields = ["index_name", "name", "label", "key"]
    fieldsets = [
        (None, {"fields": ["index_name", "name", "label", "enabled"]}),
        (_("Values"), {"fields": ["source", "key", "type", "many"]}),
        (
            _("How the field is used"),
            {
                "fields": [
                    "searchable",
                    "filterable",
                    "facetable",
                    "sortable",
                    "boost",
                    "language",
                ]
            },
        ),
        (_("Search forms"), {"fields": ["in_form", "position", "facet_size"]}),
        (_("For experts"), {"fields": ["options"], "classes": ["collapse"]}),
    ]
