"""Admin for index configuration: each field's ``FieldConfig``.

Edited against the code: the form only offers indexes, fields and attribute
sources the code declares, and shows what the code says next to each
setting. The console's Fields pages are the main way in; this list is for
engine options and bulk changes.
"""

import re
from typing import Any

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.models import FieldConfig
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


class FieldConfigForm(forms.ModelForm):
    index_name = forms.ChoiceField(
        label=_("Index"),
        choices=index_choices,
        help_text=_("The search index the field belongs to."),
    )

    class Meta:
        model = FieldConfig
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
            required=False,
            choices=[("", "—"), *((name, name) for name in sources)],
            help_text=_(
                "For added fields: where the values come from, one of the index's "
                "attribute sources declared in its code."
            ),
        )
        declared = (
            index._fields.get(_bound_value(self, "name") or "") if index else None
        )
        if declared is None:
            return
        # A field of the code: show what the code says, so a setting is a
        # visible choice.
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
        self.fields["label"].widget.attrs["placeholder"] = (
            defaults["label"] or declared.name
        )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        index = _index_named(cleaned.get("index_name"))
        name = cleaned.get("name") or ""
        if index is None:
            return cleaned
        if cleaned.get("origin") == FieldConfig.Origin.CODE:
            if name not in index._fields:
                self.add_error(
                    "name",
                    _("%(index)s has no field %(field)s; its fields: %(fields)s.")
                    % {
                        "index": index._meta.name,
                        "field": name,
                        "fields": ", ".join(index._fields),
                    },
                )
            return cleaned
        if name and not _NAME.match(name):
            self.add_error(
                "name",
                _(
                    "Use lowercase letters, digits and underscores, starting with a letter."
                ),
            )
        if name in index._fields:
            self.add_error("name", _("The code already has a field with this name."))
        if cleaned.get("source") not in index._attributes:
            self.add_error(
                "source",
                _("%(index)s has no attribute source %(source)s.")
                % {"index": index._meta.name, "source": cleaned.get("source") or "—"},
            )
        if not cleaned.get("key"):
            self.add_error("key", _("Which attribute to read."))
        if not cleaned.get("type"):
            self.add_error("type", _("How the values are stored."))
        if cleaned.get("many") and cleaned.get("sortable"):
            self.add_error(
                "sortable", _("Fields with several values can't be sorted on.")
            )
        return cleaned


@admin.register(FieldConfig)
class FieldConfigAdmin(admin.ModelAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        # Edited on each index's Fields pages; reachable here for engine options.
        return False

    form = FieldConfigForm
    list_display = ["index_name", "name", "origin", "summary", "updated_at"]
    list_filter = ["index_name", "origin", "enabled"]
    search_fields = ["index_name", "name", "label", "key"]
    fieldsets = [
        (None, {"fields": ["index_name", "name", "origin", "label", "enabled"]}),
        (
            _("Added fields: their values"),
            {"fields": ["source", "key", "type", "many"]},
        ),
        (_("How the field is used"), {"fields": [*FLAGS, "boost", "language"]}),
        (_("For experts"), {"fields": ["options"], "classes": ["collapse"]}),
    ]

    @admin.display(description=_("settings"))
    def summary(self, obj: FieldConfig) -> str:
        parts = [f"{obj.source}.{obj.key} ({obj.type})"] if obj.added else []
        parts += [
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
        self, request: HttpRequest, obj: FieldConfig, form: Any, change: bool
    ) -> None:
        index = _index_named(obj.index_name)
        declared = index._fields.get(obj.name) if index and not obj.added else None
        if declared is not None:
            # What the code says now, to notice when it changes under this.
            obj.code_defaults = configuration.code_defaults(declared)
        super().save_model(request, obj, form, change)
