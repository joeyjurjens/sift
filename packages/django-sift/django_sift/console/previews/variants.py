"""What each variant recipe would store for a field's own values, before
adding it, and whether a search someone types would find them.

Keyword recipes go through their normalizer, exactly as indexing does.
Text recipes go through their analyzer on an engine that applies analyzers
(Elasticsearch, OpenSearch, Solr; ``Feature.TEXT_ANALYZERS``): the tokens the
engine would store. Elsewhere the engine analyses text its own way, so
the page says that instead of guessing.
"""

from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext as _

from django_sift.configuration.variants import VariantRecipe
from django_sift.console.base import console_search
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.schema.index import Index
from python_sift.text.analysis import PRESETS

SAMPLES = 3
"""Values shown per recipe."""
SCANNED = 30
"""Documents read to find them."""
MAX_QUERY = 200


@dataclass
class Row:
    value: str
    tokens: tuple[str, ...]
    finds: bool | None = None
    """Whether the typed search finds the value; None without a search."""


@dataclass
class RecipePreview:
    recipe: VariantRecipe
    rows: list[Row] = field(default_factory=list)
    note: str = ""
    """Why there are no rows, when there aren't."""


def samples(
    index: type[Index], name: str, request: Any = None, *, limit: int = SAMPLES
) -> list[str]:
    """A few different values of the field, from its documents."""
    try:
        hits = (
            console_search(index, request)
            .page(1, size=max(SCANNED, limit * 10))
            .cache(False)
            .execute()
        )
    except Exception:  # noqa: BLE001 - no values to show, not a broken page
        return []
    found: list[str] = []
    for hit in hits.hits:
        value = hit.doc._data.get(name)
        for item in value if isinstance(value, list) else [value]:
            text = str(item).strip() if item not in (None, "") else ""
            if text and text not in found:
                found.append(text)
            if len(found) == limit:
                return found
    return found


def _analyzing_backend(index: type[Index]) -> str:
    aliases = backends.supporting(Feature.TEXT_ANALYZERS)
    own = [alias for alias in index._meta.backends if alias in aliases]
    return (own or aliases or [""])[0]


def preview(
    index: type[Index],
    recipes: list[VariantRecipe],
    values: list[str],
    query: str = "",
) -> list[RecipePreview]:
    query = query.strip()[:MAX_QUERY]
    alias = _analyzing_backend(index)
    found = []
    for recipe in recipes:
        shown = RecipePreview(recipe)
        if recipe.normalizer is not None:
            normalize = recipe.normalizer
            wanted = normalize(query) if query else None
            for value in values:
                stored = normalize(value)
                shown.rows.append(
                    Row(value, (stored,), None if wanted is None else stored == wanted)
                )
        elif recipe.analyzer in PRESETS and alias:
            spec = PRESETS[recipe.analyzer]
            try:
                backend = backends[alias]
                searched = (
                    set(backend.explain(spec, query, searching=True)[-1].tokens)
                    if query
                    else None
                )
                for value in values:
                    stages = backend.explain(spec, value)
                    tokens = stages[-1].tokens if stages else ()
                    shown.rows.append(
                        Row(
                            value,
                            tuple(tokens),
                            None
                            if searched is None
                            else bool(searched) and searched <= set(tokens),
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - shown on the page
                shown.rows = []
                shown.note = f"{type(exc).__name__}: {exc}"
        elif recipe.type == "keyword":
            for value in values:
                shown.rows.append(
                    Row(value, (value,), None if not query else value == query)
                )
        elif recipe.language:
            shown.note = _("Shown once its language is picked and it's added.")
        else:
            shown.note = _(
                "Your search engine handles words its own way: try it under “Try "
                "a search” once it's added and the index is rebuilt."
            )
        if not values and not shown.note:
            shown.note = _("No values to show yet: no item has one.")
        found.append(shown)
    return found
