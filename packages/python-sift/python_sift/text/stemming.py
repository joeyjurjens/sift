"""Word forms for backends without per-field language analysis."""

from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature, Features
from python_sift.text import languages

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Stem = Callable[[str], str]


def unchanged(word: str) -> str:
    return word


def for_index(
    index: type["Index"], features: Features, *, native: str | None = None
) -> dict[str, Stem]:
    if not features.has(Feature.TEXT_STEMMING):
        return {}
    # Snowball stemmers keep the word they are working on. Share one per
    # language within a write or search, never between concurrent requests.
    by_language: dict[str, Stem] = {}
    fields = {}
    for name, field in index.get_fields().items():
        language = languages.get(field.element.language)
        if not field.searchable or not language or language.code == native:
            continue
        if language.code not in by_language:
            import snowballstemmer

            stemmer = snowballstemmer.stemmer(language.name.lower())
            by_language[language.code] = lru_cache(maxsize=4096)(stemmer.stemWord)
        fields[name] = by_language[language.code]
    return fields
