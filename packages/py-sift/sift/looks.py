"""Looks: how a facet's values show, one aspect at a time.

A look answers one question about a value: its label, its colour, its
image. A facet holds any number of them (``Facet(field, looks=[...])``),
and each widget reads the kinds it draws: checkboxes the label, swatches
the colour, an image grid the image. New kinds and new sources plug in
without anything else changing.

Looks come from code (a mapping), from a rule (``ColourNames`` reads
colours from the values' own words), or from wherever a project keeps
them (django-sift's admin stores them per value). When several looks of
one kind know a value, the first wins, so specific ones go before
general ones.

    Facet(ProductIndex.colour, looks=[
        Labels({"navy": "Navy blue"}),
        ColourNames(),
    ])
"""

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any, ClassVar

from sift.css_colours import NAMED

LABEL = "label"
COLOUR = "colour"
IMAGE = "image"

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class Look:
    """One aspect of how values show. ``kind`` names the aspect; ``of()``
    gives a value's, or ``None`` when this look doesn't know it."""

    kind: ClassVar[str]

    def of(self, value: Any) -> Any:
        raise NotImplementedError


class Mapped(Look):
    """A look from a mapping or a function. Mappings are matched on the
    value itself, then on its text, so ``{"True": ...}`` finds ``True``."""

    def __init__(self, values: Mapping[Any, Any] | Callable[[Any], Any]) -> None:
        if isinstance(values, Mapping):
            self.values: Mapping[Any, Any] | None = dict(values)
            self.function: Callable[[Any], Any] | None = None
        else:
            self.values, self.function = None, values

    def of(self, value: Any) -> Any:
        if self.function is not None:
            return self.function(value)
        assert self.values is not None
        found = self.values.get(value)
        return found if found is not None else self.values.get(str(value))


class Labels(Mapped):
    """Text shown for values, e.g. ``{"True": "In stock"}``."""

    kind = LABEL


class Colours(Mapped):
    """Colours for values, like ``#1e40af``: for swatches."""

    kind = COLOUR

    def __init__(self, values: Mapping[Any, str] | Callable[[Any], Any]) -> None:
        if isinstance(values, Mapping):
            wrong = [c for c in values.values() if not _HEX.match(str(c))]
            if wrong:
                raise ValueError(f"Colours are like #1e40af, not {wrong[0]!r}.")
        super().__init__(values)


class Images(Mapped):
    """Image URLs for values: brand logos, flags, icons."""

    kind = IMAGE


# Colour families and the words that mean them, for names CSS doesn't
# have ("burgundy" is red) and for suggesting value groups.
FAMILIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "Red": ("#dc2626", ("red", "burgundy", "maroon", "crimson", "ruby", "scarlet",
                        "cherry", "wine", "bordeaux")),
    "Orange": ("#ea580c", ("orange", "coral", "apricot", "rust", "terracotta", "peach")),
    "Yellow": ("#eab308", ("yellow", "mustard", "lemon", "ochre")),
    "Green": ("#16a34a", ("green", "olive", "mint", "sage", "emerald", "lime", "forest")),
    "Blue": ("#2563eb", ("blue", "navy", "marine", "azure", "cobalt", "denim", "indigo",
                         "sky", "teal", "turquoise", "aqua", "petrol")),
    "Purple": ("#7c3aed", ("purple", "violet", "lilac", "lavender", "plum", "mauve",
                           "aubergine")),
    "Pink": ("#ec4899", ("pink", "rose", "fuchsia", "magenta", "blush", "salmon")),
    "Brown": ("#92400e", ("brown", "chocolate", "coffee", "cognac", "tan", "camel",
                          "caramel", "walnut", "mocha")),
    "Beige": ("#d6c7a1", ("beige", "cream", "sand", "khaki", "taupe", "ecru", "natural",
                          "nude")),
    "White": ("#ffffff", ("white", "ivory", "snow")),
    "Grey": ("#6b7280", ("grey", "gray", "charcoal", "anthracite", "slate", "graphite")),
    "Black": ("#111827", ("black", "jet", "ebony", "onyx")),
    "Gold": ("#d4a017", ("gold", "golden", "brass")),
    "Silver": ("#c0c0c0", ("silver", "chrome")),
}  # fmt: skip


class ColourNames(Look):
    """Colours read from the values' names, as CSS names colours
    (``sift.css_colours``, from the CSS Color specification): "Sky blue" is
    CSS's ``skyblue``, "Navy blue" its ``navy``. Names CSS doesn't have
    ("Burgundy", "Mustard") fall back to the colour family their word
    belongs to (``FAMILIES``). Values naming no colour get none."""

    kind = COLOUR

    def __init__(
        self,
        named: Mapping[str, str] | None = None,
        families: Mapping[str, tuple[str, Iterable[str]]] | None = None,
    ) -> None:
        self.named = dict(NAMED if named is None else named)
        self.words: dict[str, str] = {}
        for colour, words in (FAMILIES if families is None else families).values():
            for word in words:
                self.words.setdefault(word, colour)

    def of(self, value: Any) -> Any:
        words = re.findall(r"[^\W_]+", str(value).casefold())
        # The longest run of words that's a CSS name, leftmost first: the
        # whole "dark olive green", else "navy" of "navy blue".
        for size in range(len(words), 0, -1):
            for start in range(len(words) - size + 1):
                found = self.named.get("".join(words[start : start + size]))
                if found is not None:
                    return found
        for word in words:
            if word in self.words:
                return self.words[word]
        return None


def first(looks: Iterable[Look], kind: str, value: Any) -> Any:
    """The first answer among ``looks`` of ``kind`` for ``value``."""
    for look in looks:
        if look.kind == kind:
            found = look.of(value)
            if found is not None and found != "":
                return found
    return None
