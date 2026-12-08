"""The dropdown a visitor gets for what they typed, put together from a
form's ``Suggestions``: the searches, then the items, each item its lines
with values shown as people read them (labels, prices, pictures).

``AutocompleteView`` serves it as HTML or JSON, and the search console
previews it from the same code, so what the admin sees is what visitors
get.
"""

import datetime as dt
import html
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.utils import formats
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext as _

from django_sift import configuration
from django_sift.suggestions.definition import Line, Show, Suggestions
from django_sift.thumbnails import Size, thumbnail_urls
from python_sift.display.looks import LABEL
from python_sift.query.nodes import Autocomplete
from python_sift.query.search import Search
from python_sift.results import Hit, Results
from python_sift.schema.fields import TextField
from python_sift.schema.index import Index

TEMPLATE = "sift/suggestions/dropdown.html"
"""The dropdown's template; ``item.html`` and ``search.html`` beside it
show one item and one search."""

LISTED = 5
"""Values of a list shown in a line, at most."""


@dataclass(frozen=True)
class Picture:
    url: str
    width: int
    height: int


@dataclass(frozen=True)
class Part:
    """One line of an item, ready to show."""

    field: str
    show: Show
    name: str
    """The field's name for people, when the line shows it ("Brand")."""
    text: str
    """The value as text, e.g. "€ 24.50"."""
    html: SafeString
    """The text as safe HTML; a title's with the typed letters in <mark>."""
    value: Any
    """The value as JSON, e.g. "24.50" for a price."""
    picture: Picture | None = None


@dataclass(frozen=True)
class Item:
    """A document suggested for what was typed."""

    id: str
    label: str
    """What choosing it puts in the search box: its title."""
    parts: tuple[Part, ...]
    document: dict[str, Any]
    """The values of its lines' fields, as JSON."""
    url: str = ""
    """Where choosing it goes, when the view says (``get_item_url``)."""

    @property
    def pictures(self) -> list[Part]:
        return [part for part in self.parts if part.show == Show.IMAGE]

    @property
    def texts(self) -> list[Part]:
        return [part for part in self.parts if part.show in (Show.TITLE, Show.TEXT)]

    @property
    def prices(self) -> list[Part]:
        return [part for part in self.parts if part.show == Show.PRICE]


@dataclass(frozen=True)
class Query:
    """A search suggested for what was typed."""

    query: str
    html: SafeString
    """The search as safe HTML, with what was typed in <mark>."""


@dataclass(frozen=True)
class Dropdown:
    text: str
    """What the visitor typed."""
    searches: tuple[Query, ...] = ()
    items: tuple[Item, ...] = ()
    items_label: str = ""
    """What the items are, for their heading: "Products"."""
    pictures: int = 0
    """The pictures' size, for items without one to keep their place."""

    def __bool__(self) -> bool:
        return bool(self.searches or self.items)

    def to_json(self) -> dict[str, Any]:
        return {
            "query": self.text,
            "searches": [
                {"query": search.query, "html": str(search.html)}
                for search in self.searches
            ],
            "items_label": self.items_label,
            "items": [
                {
                    "id": item.id,
                    "label": item.label,
                    "url": item.url,
                    "lines": [
                        {
                            "field": part.field,
                            "show": str(part.show),
                            "name": part.name,
                            "text": part.text,
                            "html": str(part.html),
                            "value": part.value,
                            "picture": None
                            if part.picture is None
                            else {
                                "url": part.picture.url,
                                "width": part.picture.width,
                                "height": part.picture.height,
                            },
                        }
                        for part in item.parts
                    ],
                    "document": item.document,
                }
                for item in self.items
            ],
        }


def items_search(
    search: Search[Any], suggestions: Suggestions, text: str
) -> Search[Any]:
    """``search`` narrowed to the items to suggest for ``text``: every word
    matching, the last as a start (``Autocomplete``), the titles marked,
    only the lines' fields fetched."""
    index = search.index
    lines = suggestions.lines_for(index)
    fields = index.get_fields()
    titles = [
        fields[line.name]
        for line in lines
        if line.show == Show.TITLE and isinstance(fields.get(line.name), TextField)
    ]
    found = search.query(Autocomplete(text))
    if titles:
        found = found.highlight(*titles)
    names = [line.name for line in lines if line.name in fields]
    if names:
        found = found.only(*dict.fromkeys(names))
    return found.page(1, size=max(1, suggestions.items))


def queries(typed: str, found: Sequence[str]) -> tuple[Query, ...]:
    """``found`` searches with ``typed`` (normalised) marked where they
    start with it, or have a word that does."""
    marked = []
    for query in found:
        start = 0 if query.startswith(typed) else query.find(f" {typed}") + 1
        end = start + len(typed)
        marked.append(
            Query(
                query,
                mark_safe(  # noqa: S308 - each piece is escaped
                    html.escape(query[:start])
                    + f"<mark>{html.escape(query[start:end])}</mark>"
                    + html.escape(query[end:])
                ),
            )
        )
    return tuple(marked)


def build(
    index: type[Index],
    suggestions: Suggestions,
    text: str,
    *,
    searches: Sequence[str] = (),
    results: Results[Any] | None = None,
    url_of: Callable[[Hit[Any]], str] | None = None,
    typed: str = "",
) -> Dropdown:
    """The dropdown for ``text``: ``searches`` found for it (``typed`` is
    the text as searches are normalised), and the items among ``results``,
    each shown in the suggestions' lines. ``url_of`` gives an item's page."""
    lines = suggestions.lines_for(index)
    hits = list(results.hits) if results is not None else []
    pictures = _pictures(index, lines, hits)
    items = []
    for hit in hits:
        parts = tuple(
            part
            for position, line in enumerate(lines)
            if (part := _part(index, line, hit, pictures.get(position, {})))
        )
        label = next(
            (part.text for part in parts if part.show == Show.TITLE),
            next((part.text for part in parts if part.show == Show.TEXT), hit.id),
        )
        names = [line.name for line in lines if line.name in index.get_fields()]
        items.append(
            Item(
                id=hit.id,
                label=label,
                parts=parts,
                document=hit.to_json(names)["document"] if names else {},
                url=(url_of(hit) or "") if url_of else "",
            )
        )
    return Dropdown(
        text=text,
        searches=queries(typed, searches) if typed else (),
        items=tuple(items),
        items_label=items_label(index),
        pictures=max(
            (line.size for line in lines if line.show == Show.IMAGE), default=0
        ),
    )


def items_label(index: type[Index]) -> str:
    """What an index's documents are, for people: its model's plural name
    ("Products"), else "Matches"."""
    get_model = getattr(index, "get_model", None)
    model = get_model() if get_model else None
    plural = str(model._meta.verbose_name_plural) if model is not None else ""
    return plural[:1].upper() + plural[1:] if plural else _("Matches")


def _pictures(
    index: type[Index], lines: Sequence[Line], hits: Sequence[Hit[Any]]
) -> dict[int, dict[str, str]]:
    """Each picture line's addresses, by value: one call per line, so a
    dropdown's pictures cost one query, not one per item."""
    fields = index.get_fields()
    found = {}
    for position, line in enumerate(lines):
        if line.show != Show.IMAGE or line.name not in fields:
            continue
        values = [_first(hit.doc._data.get(line.name)) for hit in hits]
        found[position] = dict(
            thumbnail_urls(index, fields[line.name], values, Size(line.size, line.size))
        )
    return found


def _first(value: Any) -> Any:
    return value[0] if isinstance(value, list | tuple) and value else value


def _part(
    index: type[Index], line: Line, hit: Hit[Any], pictures: dict[str, str]
) -> Part | None:
    field = index.get_fields().get(line.name)
    value = hit.doc._data.get(line.name)
    if field is None or value in (None, "", []):
        return None
    name = field.display_label if line.labelled else ""
    as_json = field.to_json(value)
    if line.show == Show.IMAGE:
        url = pictures.get(str(_first(value)))
        if not url:
            return None
        return Part(
            line.name,
            line.show,
            name,
            "",
            mark_safe(""),  # noqa: S308 - empty
            as_json,
            Picture(url, line.size, line.size),
        )
    if line.show == Show.PRICE:
        text = _price(value, line.currency)
        return Part(line.name, line.show, name, text, escape(text), as_json)
    text = _text(index, line.name, value)
    fragments = hit.highlights.get(line.name) if line.show == Show.TITLE else None
    shown = (
        mark_safe(fragments[0])  # noqa: S308 - the engine's, escaped by sift
        if fragments
        else escape(text)
    )
    return Part(line.name, line.show, name, text, shown, as_json)


def _price(value: Any, currency: str) -> str:
    try:
        amount = Decimal(str(_first(value)))
    except ArithmeticError:
        return str(value)
    number = formats.number_format(amount, decimal_pos=2, use_l10n=True)
    return f"{currency}\N{NO-BREAK SPACE}{number}" if currency else number


def _text(index: type[Index], field: str, value: Any) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(_text(index, field, each) for each in value[:LISTED])
    label = _label(index, field, value)
    if label is not None:
        return label
    if isinstance(value, bool):
        return _("Yes") if value else _("No")
    if isinstance(value, int | float | Decimal | dt.date):
        return str(formats.localize(value, use_l10n=True))
    return str(value)


def _label(index: type[Index], field: str, value: Any) -> str | None:
    """The value's label set in the console, e.g. "In stock" for yes."""
    for look in configuration.stored_looks(index._meta.name, field):
        if look.kind == LABEL and (found := look.of(value)) is not None:
            return str(found)
    return None
