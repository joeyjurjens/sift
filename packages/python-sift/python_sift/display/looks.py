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

from python_sift.display.colours import NAMED
from python_sift.exceptions import ConfigurationError

LABEL = "label"
COLOUR = "colour"
IMAGE = "image"
SYMBOL = "symbol"

type ValueLabels = Mapping[Any, str] | Callable[[Any], str]
"""What a labels look is made from: a mapping of values to their text, or a
function giving a value's text."""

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

    def __init__(self, values: ValueLabels) -> None:
        super().__init__(values)


class Colours(Mapped):
    """Colours for values, like ``#1e40af``: for swatches."""

    kind = COLOUR

    def __init__(self, values: Mapping[Any, str] | Callable[[Any], Any]) -> None:
        if isinstance(values, Mapping):
            wrong = [c for c in values.values() if not _HEX.match(str(c))]
            if wrong:
                raise ConfigurationError(f"Colours are like #1e40af, not {wrong[0]!r}.")
        super().__init__(values)


class Images(Mapped):
    """Image URLs for values: brand logos, flags, icons."""

    kind = IMAGE


class Symbols(Mapped):
    """A short symbol shown before values: an emoji, ``{"eco": "♻"}``."""

    kind = SYMBOL


COUNTRIES = frozenset(
    """ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj
    bl bm bn bo bq br bs bt bv bw by bz ca cc cd cf cg ch ci ck cl cm cn co cr cu
    cv cw cx cy cz de dj dk dm do dz ec ee eg eh er es et fi fj fk fm fo fr ga gb
    gd ge gf gg gh gi gl gm gn gp gq gr gs gt gu gw gy hk hm hn hr ht hu id ie il
    im in io iq ir is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la lb lc li
    lk lr ls lt lu lv ly ma mc md me mf mg mh mk ml mm mn mo mp mq mr ms mt mu mv
    mw mx my mz na nc ne nf ng ni nl no np nr nu nz om pa pe pf pg ph pk pl pm pn
    pr ps pt pw py qa re ro rs ru rw sa sb sc sd se sg sh si sj sk sl sm sn so sr
    ss st sv sx sy sz tc td tf tg th tj tk tl tm tn to tr tt tv tw tz ua ug um us
    uy uz va vc ve vg vi vn vu wf ws ye yt za zm zw""".split()
)
"""ISO 3166-1 alpha-2 country codes, lowercase."""

LANGUAGE_COUNTRIES: dict[str, str] = {
    "en": "gb", "nl": "nl", "de": "de", "fr": "fr", "es": "es", "it": "it",
    "pt": "pt", "sv": "se", "da": "dk", "nb": "no", "nn": "no", "fi": "fi",
    "is": "is", "pl": "pl", "cs": "cz", "sk": "sk", "sl": "si", "hr": "hr",
    "sr": "rs", "bg": "bg", "ro": "ro", "hu": "hu", "el": "gr", "et": "ee",
    "lv": "lv", "lt": "lt", "uk": "ua", "ru": "ru", "tr": "tr", "he": "il",
    "ja": "jp", "ko": "kr", "zh": "cn", "th": "th", "vi": "vn", "id": "id",
    "ms": "my", "hi": "in", "ga": "ie", "ca": "ad", "eu": "es", "fa": "ir",
}  # fmt: skip
"""Languages whose flag is one country's, for language codes ("en", "nl")."""


class Flags(Look):
    """Flags as emoji, for values that are country codes (``Flags()``: "NL",
    "be") or language codes (``Flags(languages=True)``: "nl", "en-GB",
    "pt_BR"; the region's flag when one is given, else the language's
    country from ``LANGUAGE_COUNTRIES``, or a mapping of your own:
    ``Flags(languages={"en": "us"})``). The two differ: "sv" is Swedish as a
    language and El Salvador as a country.

    Emoji flags need no files, but Windows shows them as two letters; for
    pictures, map codes to image URLs with ``Images`` instead."""

    kind = SYMBOL

    def __init__(self, languages: bool | Mapping[str, str] = False) -> None:
        self.languages: dict[str, str] | None = None
        if languages:
            extra = languages if isinstance(languages, Mapping) else {}
            self.languages = {**LANGUAGE_COUNTRIES, **extra}

    def country(self, value: Any) -> str | None:
        code = str(value).strip().casefold().replace("_", "-")
        if self.languages is None:
            return code if code in COUNTRIES else None
        language, _, region = code.partition("-")
        if region in COUNTRIES:
            return region
        return self.languages.get(language)

    def of(self, value: Any) -> Any:
        country = self.country(value)
        if country is None:
            return None
        return "".join(chr(0x1F1E6 + ord(letter) - ord("a")) for letter in country)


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
    (``python_sift.display.colours``, from the CSS Color specification): "Sky blue" is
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
