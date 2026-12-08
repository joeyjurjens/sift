"""Recipes for variants the admin adds: a field's value stored another way.

One value often serves several searches: a product title read as words on
the search page, as you type in suggestions, exactly for sorting A to Z. A
variant (``Field(variant_of=...)``) stores the same value again, its own
way; a recipe is one such way, with what it's for. The admin picks a
recipe on a field's page; ``changes.add_variant`` makes the field.

A project adds a recipe with ``register(VariantRecipe(...))``.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext_lazy as _

from python_sift.backends.base.features import Feature
from python_sift.schema.fields import Field, TextField
from python_sift.text.normalizers import INSENSITIVE, Normalizer


def _texts(declared: Field[Any]) -> bool:
    return declared.element.type_name in ("text", "keyword")


@dataclass(frozen=True)
class VariantRecipe:
    name: str
    title: Any
    help: Any
    suffix: str
    """Added to the field's name for the variant's, e.g. ``_typing``."""
    type: str
    """The variant's field type: ``text`` or ``keyword``."""
    analyzer: str = ""
    """A built-in analyzer (``python_sift.text.analysis.PRESETS``) for a text variant."""
    flags: dict[str, bool] = field(default_factory=dict)
    """searchable, filterable, facetable, sortable."""
    example: tuple[str, str] = ("", "")
    """A value, and what a visitor types that finds it."""
    fits: Callable[[Field[Any]], bool] = _texts
    """Whether a field can have this variant."""
    requires: Feature | None = None
    """What the engine must do for the recipe to work, e.g. analyzers per
    field (``Feature.TEXT_ANALYZERS``); the console offers it only then."""
    language: bool = False
    """Whether the admin picks a language for it."""
    named: Any = ""
    """How the variant is told apart from its field in labels: the field's
    label and this, e.g. "Title, sorted"."""
    normalizer: Normalizer | None = None
    """For keyword variants: how values are stored and compared
    (``python_sift.text.normalizers``); the admin may pick other steps."""


RECIPES: dict[str, VariantRecipe] = {}


def register(recipe: VariantRecipe) -> VariantRecipe:
    RECIPES[recipe.name] = recipe
    return recipe


def recipes_for(declared: Field[Any]) -> list[VariantRecipe]:
    return [recipe for recipe in RECIPES.values() if recipe.fits(declared)]


register(
    VariantRecipe(
        "exact",
        _("Exact value"),
        _(
            "The whole value as one, case and accents aside: filters that match "
            "it exactly, and sorting A to Z by it, e.g. a title list in order."
        ),
        "_exact",
        "keyword",
        flags={"filterable": True, "sortable": True},
        # "Exactly" as people mean it: case, accents and spacing don't matter.
        normalizer=INSENSITIVE,
        named=_("sorted"),
    )
)
register(
    VariantRecipe(
        "whole",
        _("Whole value, in searches"),
        _(
            "Text searches match the whole value, or its start, ignoring what you "
            "choose below: e.g. dashes and spaces in reference numbers."
        ),
        "_match",
        "keyword",
        flags={"searchable": True, "filterable": True},
        normalizer=INSENSITIVE,
        requires=Feature.TEXT_KEYWORD_VALUES,
        named=_("as typed"),
    )
)
register(
    VariantRecipe(
        "typing",
        _("As you type"),
        _(
            "Finds the value from the first letters of its words, for search "
            "boxes that suggest while typing. Use it in the “As you type” search."
        ),
        "_typing",
        "text",
        analyzer="search_as_you_type",
        flags={"searchable": True},
        example=("Lighthouse keepers", "light kee"),
        requires=Feature.TEXT_ANALYZERS,
        named=_("as you type"),
    )
)
register(
    VariantRecipe(
        "names",
        _("Without accents"),
        _("Accents and capitals don't matter. For people, places and brands."),
        "_names",
        "text",
        analyzer="names",
        flags={"searchable": True},
        example=("Zoë Saldaña", "zoe saldana"),
        requires=Feature.TEXT_ANALYZERS,
        named=_("without accents"),
    )
)
register(
    VariantRecipe(
        "words",
        _("Its words"),
        _("A keyword's words searched like text, in any order."),
        "_words",
        "text",
        analyzer="standard",
        flags={"searchable": True},
        example=("Rome, Italy", "italy"),
        fits=lambda declared: declared.element.type_name == "keyword",
        named=_("words"),
    )
)
register(
    VariantRecipe(
        "language",
        _("In another language"),
        _(
            "The text searched with another language's stemming and stopwords, "
            "e.g. Dutch visitors searching English texts."
        ),
        "_",
        "text",
        flags={"searchable": True},
        fits=lambda declared: isinstance(declared.element, TextField),
        requires=Feature.TEXT_LANGUAGE,
        language=True,
    )
)
