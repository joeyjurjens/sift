"""What a search page's suggestions show: the searches, the items, and the
lines each item is made of.

A form says it in code, and the admin changes it in the search console
(``models.SearchSuggestions``); what the admin leaves alone follows the
code::

    class ProductSearchForm(SearchForm):
        class Meta:
            index = ProductIndex
            suggestions = Suggestions(
                searches=3,
                items=5,
                lines=(
                    Line(ProductIndex.image, Show.IMAGE),
                    Line(ProductIndex.name, Show.TITLE),
                    Line(ProductIndex.price, Show.PRICE, currency="€"),
                ),
            )
"""

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from django.utils.translation import gettext_lazy as _

from python_sift.schema.fields import Field, TextField
from python_sift.schema.index import Index

SEARCHES = 5
ITEMS = 5
MAX_SHOWN = 20
"""The most searches, and the most items, a dropdown shows."""


class Show(StrEnum):
    """How a line shows its field's value."""

    TITLE = "title"
    TEXT = "text"
    IMAGE = "image"
    PRICE = "price"

    @property
    def label(self) -> Any:
        return SHOW_LABELS[self]


SHOW_LABELS = {
    Show.TITLE: _("Title"),
    Show.TEXT: _("Text"),
    Show.IMAGE: _("Picture"),
    Show.PRICE: _("Price"),
}

SIZES = {32: _("Small"), 48: _("Medium"), 64: _("Large")}
"""The pictures' sizes, in CSS pixels, square."""


@dataclass(frozen=True)
class Line:
    """One line of every suggested item: a field's value, shown as
    ``show`` says. ``labelled`` puts the field's name before it ("Brand:
    Acme"); ``size`` is a picture's, ``currency`` what goes before a price."""

    field: Field[Any] | str
    show: Show = Show.TEXT
    labelled: bool = False
    size: int = 48
    currency: str = ""

    def __post_init__(self) -> None:
        # Kept by name, so lines from code and from the admin compare equal.
        object.__setattr__(self, "field", self.name)
        object.__setattr__(self, "show", Show(self.show))

    @property
    def name(self) -> str:
        return self.field if isinstance(self.field, str) else self.field.name


@dataclass(frozen=True)
class Suggestions:
    """What the dropdown under a search box shows as visitors type: up to
    ``searches`` searches (0 for none), then up to ``items`` items (0 for
    none), each made of ``lines``. Without lines, an item is its title:
    the index's first as-you-type text field."""

    searches: int = SEARCHES
    items: int = ITEMS
    lines: tuple[Line, ...] = ()

    def lines_for(self, index: type[Index]) -> tuple[Line, ...]:
        """The lines, or the index's title when there are none."""
        if self.lines:
            return self.lines
        title = title_field(index)
        return (Line(title, Show.TITLE),) if title else ()


@dataclass(frozen=True)
class SuggestionsEntry:
    """The admin's changes to a form's suggestions (``models.SearchSuggestions``):
    None, and no lines, keep what the form's code says."""

    searches_shown: bool | None = None
    searches: int | None = None
    items_shown: bool | None = None
    items: int | None = None
    lines: tuple[Line, ...] = ()

    def applied_to(self, code: Suggestions) -> Suggestions:
        return Suggestions(
            searches=_count(
                self.searches_shown, self.searches, code.searches, SEARCHES
            ),
            items=_count(self.items_shown, self.items, code.items, ITEMS),
            lines=self.lines or code.lines,
        )


def _count(shown: bool | None, count: int | None, code: int, default: int) -> int:
    if not (shown if shown is not None else code > 0):
        return 0
    return count if count is not None else code or default


def title_field(index: type[Index]) -> str | None:
    """The field that names an item: the first text field searched as
    visitors type, else the first named like a title, else the first text
    field."""
    fields = index.get_fields()
    texts = [name for name, field in fields.items() if isinstance(field, TextField)]
    typed = [name for name in texts if getattr(fields[name], "autocomplete", False)]
    named = [name for name in ("title", "name", "label", "headline") if name in fields]
    return next(iter(typed or named or texts), None)


def code_suggestions(form_class: type[Any]) -> Suggestions:
    """What the form's code says: ``Meta.suggestions``, else the defaults."""
    meta = getattr(form_class, "Meta", None)
    found = getattr(meta, "suggestions", None)
    return found if isinstance(found, Suggestions) else Suggestions()


def suggestions_for(form_class: type[Any]) -> Suggestions:
    """What the form's suggestions show: its code, with the admin's changes."""
    from django_sift import configuration

    code = code_suggestions(form_class)
    key = getattr(getattr(form_class, "Meta", None), "key", "")
    entry = configuration.form_suggestions(key) if key else None
    return entry.applied_to(code) if entry else code


def with_lines(suggestions: Suggestions, index: type[Index]) -> Suggestions:
    """``suggestions`` with its lines spelled out, the default title too."""
    return replace(suggestions, lines=suggestions.lines_for(index))
