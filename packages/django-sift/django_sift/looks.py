"""The kinds of look the admin can set per value: a label, a colour, an
image. Each kind says how its data is checked and entered, and which core
look (``sift.looks``) it becomes; storage is one row per value and kind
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

from sift import looks as core
from sift.fields import Field, ListField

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


def can_have_looks(declared: Field[Any]) -> bool:
    """Fields whose facets list values one by one: words, yes/no, whole numbers."""
    inner = declared.inner if isinstance(declared, ListField) else declared
    return inner.type_name in ("keyword", "boolean", "integer")
