"""A search page's suggestions, as edited in the console: whether the
dropdown suggests searches and items and how many, and the lines each item
shows, in order (``models.SearchSuggestions``). What equals the page's code
is saved as "follow the code", so the code can keep changing under it."""

from collections.abc import Sequence
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.configuration import changes
from django_sift.console.controls import SwitchField, on
from django_sift.forms.managed import ManagedForm
from django_sift.suggestions.definition import (
    ITEMS,
    MAX_SHOWN,
    SEARCHES,
    SIZES,
    Line,
    Show,
    Suggestions,
    SuggestionsEntry,
    code_suggestions,
)
from python_sift.schema.fields import Numeric, VectorField
from python_sift.schema.index import Index

SHOW_HELP = {
    Show.TITLE: _("Larger, with what the visitor typed marked."),
    Show.TEXT: _("A smaller line under the title."),
    Show.IMAGE: _("A small image at the start."),
    Show.PRICE: _("An amount of money at the end."),
}


class CountsForm(forms.Form):
    searches_shown = SwitchField(label=_("Suggest searches"))
    searches = forms.IntegerField(
        label=_("How many searches"), min_value=1, max_value=MAX_SHOWN
    )
    items_shown = SwitchField(label=_("Suggest items"))
    items = forms.IntegerField(
        label=_("How many items"), min_value=1, max_value=MAX_SHOWN
    )


class LineForm(forms.Form):
    field = forms.ChoiceField(label=_("Field"))
    show = forms.ChoiceField(
        label=_("Shown as"), choices=[(show.value, show.label) for show in Show]
    )
    labelled = forms.BooleanField(label=_("Show its name too"), required=False)
    size = forms.TypedChoiceField(
        label=_("Size"),
        coerce=int,
        choices=[(size, f"{label} · {size} px") for size, label in SIZES.items()],
        initial=48,
    )
    currency = forms.CharField(
        label=_("Before the amount"),
        max_length=10,
        required=False,
        widget=forms.TextInput(attrs={"size": 4, "placeholder": "€"}),
    )
    position = forms.IntegerField(label=_("Position"), required=False)
    delete = forms.BooleanField(label=_("Remove"), required=False)

    def __init__(
        self, *args: Any, fields: Sequence[tuple[str, str]] = (), **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["field"]
        assert isinstance(field, forms.ChoiceField)
        field.choices = fields

    def line(self) -> Line | None:
        """The line, once valid; None for a removed row."""
        data = self.cleaned_data
        if not data or data.get("delete") or not data.get("field"):
            return None
        return Line(
            data["field"],
            Show(data["show"]),
            labelled=data["labelled"],
            size=data["size"],
            currency=data["currency"].strip(),
        )


class LineFormSet(forms.BaseFormSet):
    form = LineForm
    extra = 0
    min_num = 0
    max_num = 50
    absolute_max = 50
    validate_min = False
    validate_max = True
    can_order = False
    can_delete = False
    can_delete_extra = False
    renderer = None


def field_choices(index: type[Index]) -> list[tuple[str, str]]:
    """The fields a line can show, by their names for people; a name shared
    by two says which is which."""
    fields = {
        name: field
        for name, field in index.public_fields().items()
        if not isinstance(field, VectorField) and not field.grouped_from
    }
    labels = {name: str(field.display_label) for name, field in fields.items()}
    shared = {
        label for label in labels.values() if list(labels.values()).count(label) > 1
    }
    return [
        (name, f"{label} ({name})" if label in shared else label)
        for name, label in labels.items()
    ]


def numbers(index: type[Index]) -> list[str]:
    """The fields that can show as a price."""
    return [
        name for name, field in index.get_fields().items() if isinstance(field, Numeric)
    ]


class SuggestionsEditor:
    """The page's suggestions: the counts as switches and numbers, the lines
    as rows. Saving keeps only what differs from the code."""

    def __init__(self, managed: ManagedForm, data: Any = None) -> None:
        self.managed = managed
        self.index = managed.index
        self.code = code_suggestions(managed.form_class)
        self.saved = configuration.form_suggestions(managed.key)
        current = self.saved.applied_to(self.code) if self.saved else self.code
        self.counts = CountsForm(
            data,
            prefix="counts",
            initial={
                "searches_shown": current.searches > 0,
                "searches": current.searches or SEARCHES,
                "items_shown": current.items > 0,
                "items": current.items or ITEMS,
            },
        )
        self.fields = field_choices(self.index)
        self.lines = LineFormSet(
            data,
            prefix="lines",
            initial=[
                {
                    "field": line.name,
                    "show": line.show.value,
                    "labelled": line.labelled,
                    "size": line.size,
                    "currency": line.currency,
                    "position": position,
                }
                for position, line in enumerate(current.lines_for(self.index), start=1)
            ],
            form_kwargs={"fields": self.fields},
        )

    @property
    def changed(self) -> bool:
        """Whether the admin changed anything from the code."""
        return self.saved is not None

    @property
    def lines_changed(self) -> bool:
        """Whether the lines are the admin's rather than the code's."""
        return bool(self.saved and self.saved.lines)

    def rows(self) -> list[dict[str, Any]]:
        """The switches, as the console's yes/no rows show them."""
        saved = self.saved or SuggestionsEntry()
        return [
            {
                "field": self.counts["searches_shown"],
                "on": on(self.counts["searches_shown"].value()),
                "count": self.counts["searches"],
                "label": _("Suggest searches"),
                "help": _(
                    "Searches that start like what's typed: ones you add under "
                    "Insights, and popular ones that found something. Typing "
                    "“win” offers “winter coat”."
                ),
                "code": self.code.searches > 0,
                "changed": saved.searches_shown is not None,
                "code_count": self.code.searches or SEARCHES,
                "count_changed": saved.searches is not None,
            },
            {
                "field": self.counts["items_shown"],
                "on": on(self.counts["items_shown"].value()),
                "count": self.counts["items"],
                "label": _("Suggest items"),
                "help": _(
                    "Items whose words start like what's typed, so visitors can "
                    "pick one before searching: a product, an article, a house."
                ),
                "code": self.code.items > 0,
                "changed": saved.items_shown is not None,
                "code_count": self.code.items or ITEMS,
                "count_changed": saved.items is not None,
            },
        ]

    def is_valid(self) -> bool:
        valid = self.counts.is_valid() and self.lines.is_valid()
        if valid:
            try:
                changes.check_suggestions(self.managed, self.entry())
            except changes.ChangeError as exc:
                self.counts.add_error(None, str(exc))
                return False
        return valid

    def _lines(self) -> tuple[Line, ...]:
        rows = [
            (form.cleaned_data.get("position") or 0, number, line)
            for number, form in enumerate(self.lines.forms)
            if (line := form.line()) is not None
        ]
        return tuple(line for _position, _number, line in sorted(rows))

    def tried(self) -> Suggestions:
        """The suggestions as the fields stand; for the preview."""
        return self.entry().applied_to(self.code)

    def entry(self) -> SuggestionsEntry:
        """The admin's changes as the fields stand: None, and no lines,
        where they say what the code does."""
        data = self.counts.cleaned_data
        lines = self._lines()
        code_lines = self.code.lines_for(self.index)
        return SuggestionsEntry(
            searches_shown=_differs(data["searches_shown"], self.code.searches > 0),
            searches=_differs(data["searches"], self.code.searches or SEARCHES),
            items_shown=_differs(data["items_shown"], self.code.items > 0),
            items=_differs(data["items"], self.code.items or ITEMS),
            lines=() if lines == code_lines else lines,
        )

    def save(self) -> None:
        entry = self.entry()
        if entry == SuggestionsEntry():
            changes.reset_suggestions(self.managed)
        else:
            changes.save_suggestions(self.managed, entry)


def _differs[T](value: T, code: T) -> T | None:
    return None if value == code else value
