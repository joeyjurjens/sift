"""The kinds of look the admin can set per value: a label, a colour, an
image. Each kind says how its data is checked and entered, and which core
look (``sift.display.looks``) it becomes; storage is one row per value and kind
(``models.ValueLook``), so a new kind needs no new table or column.

A project adds a kind with ``register(LookKind(...))``; widgets that draw
it read it from the facet like any other.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils.translation import gettext_lazy as _

from sift.display import looks as core
from sift.schema.fields import Field, ListField

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class LookKind:
    name: str
    title: Any
    help: Any
    look: Callable[[dict[str, str]], core.Look]
    """The core look made from this kind's ``{value: data}``."""
    input_type: str = "text"
    max_length: int = 300
    placeholder: Any = ""

    def clean(self, data: str) -> str:
        """``data`` as stored; raises ``ValidationError`` saying what's wrong."""
        data = data.strip()
        if len(data) > self.max_length:
            raise ValidationError(
                _("At most %(limit)d characters."), params={"limit": self.max_length}
            )
        return data


class ColourKind(LookKind):
    def clean(self, data: str) -> str:
        data = super().clean(data)
        if data and not HEX.match(data):
            raise ValidationError(_("A colour like #1e40af."))
        return data.lower()


class ImageKind(LookKind):
    def clean(self, data: str) -> str:
        data = super().clean(data)
        if data and not data.startswith("/"):
            URLValidator(schemes=["https", "http"])(data)
        return data


KINDS: dict[str, LookKind] = {}


def register(kind: LookKind) -> LookKind:
    KINDS[kind.name] = kind
    return kind


register(
    LookKind(
        core.LABEL,
        _("Shown as"),
        _("Text visitors see instead of the value, e.g. “In stock” for yes."),
        core.Labels,
        max_length=100,
    )
)
register(
    ColourKind(
        core.COLOUR,
        _("Colour"),
        _("A colour shown beside the value: a dot next to its checkbox."),
        core.Colours,
        input_type="color",
        max_length=7,
    )
)
register(
    ImageKind(
        core.IMAGE,
        _("Image"),
        _("An image's address, shown beside the value: a logo, a flag, an icon."),
        core.Images,
        input_type="url",
        placeholder=_("https://… or /static/…"),
    )
)


register(
    LookKind(
        core.SYMBOL,
        _("Symbol"),
        _(
            "An emoji or short symbol shown before the value: a flag 🇳🇱, a star "
            "⭐, a leaf ♻. Also in dropdowns, which can't show colours or images."
        ),
        core.Symbols,
        max_length=8,
        placeholder=_("an emoji"),
    )
)


@dataclass(frozen=True)
class LookSource:
    """Looks worked out for every value at once, instead of set per value:
    colours from colour names, flags from country codes. A field turns
    sources on (``models.ValueLookSource``); values set by hand still win."""

    name: str
    title: Any
    help: Any
    kind: str
    """The kind of look it gives, e.g. ``"colour"``."""
    look: Callable[[], core.Look]


SOURCES: dict[str, LookSource] = {}


def register_source(source: LookSource) -> LookSource:
    SOURCES[source.name] = source
    return source


register_source(
    LookSource(
        "colour_names",
        _("Colours from colour names"),
        _(
            "Each value that names a colour gets it: “Sky blue”, “Navy”, "
            "“Burgundy”. CSS's named colours first, then colour families."
        ),
        core.COLOUR,
        core.ColourNames,
    )
)


register_source(
    LookSource(
        "country_flags",
        _("Flags from country codes"),
        _(
            "Each value that's a country code gets its flag: “NL” 🇳🇱, “be” 🇧🇪. "
            "Shown as emoji, so no files; Windows shows them as two letters."
        ),
        core.SYMBOL,
        core.Flags,
    )
)
register_source(
    LookSource(
        "language_flags",
        _("Flags from language codes"),
        _(
            "Each value that's a language code gets a flag: “nl” 🇳🇱, “en” 🇬🇧, "
            "“pt-BR” 🇧🇷 (the region's when given). For a site's languages; "
            "language codes differ from country codes (“sv” is Swedish, not "
            "El Salvador)."
        ),
        core.SYMBOL,
        lambda: core.Flags(languages=True),
    )
)


def can_have_looks(declared: Field[Any]) -> bool:
    """Fields whose facets list values one by one: words, yes/no, whole numbers."""
    inner = declared.inner if isinstance(declared, ListField) else declared
    return inner.type_name in ("keyword", "boolean", "integer")
