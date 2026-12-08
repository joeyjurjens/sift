"""The languages an index searches in, as console pages show and pick
them: an index per language, translated fields in one index, or objects
that each have a language."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings
from django.utils.translation import gettext as _

from python_sift.schema import translations
from python_sift.schema.index import Index
from python_sift.text.languages import LANGUAGES


class Kind(StrEnum):
    PARTITIONS = "partitions"
    """An index per language: each language counted and rebuilt alone."""
    FIELDS = "fields"
    """One index whose items hold their text in every language."""
    OBJECTS = "objects"
    """One index whose items are each in one language."""


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    default: bool = False


@dataclass(frozen=True)
class IndexLanguages:
    kind: Kind
    languages: tuple[Language, ...]

    @property
    def names(self) -> str:
        """The languages as a sentence reads them: "English and Dutch"."""
        names = [language.name for language in self.languages]
        if len(names) < 2:
            return "".join(names)
        return _("%(first)s and %(last)s") % {
            "first": ", ".join(names[:-1]),
            "last": names[-1],
        }

    def get(self, code: str) -> Language | None:
        return next((found for found in self.languages if found.code == code), None)


def language_name(code: str) -> str:
    """A language's name: the site's own (``LANGUAGES``), else sift's, else
    its code."""
    named = dict(settings.LANGUAGES)
    if code in named:
        return _(named[code])
    if code in LANGUAGES:
        return LANGUAGES[code].name
    return code


def of_index(index: type[Index]) -> IndexLanguages | None:
    """The languages ``index`` searches in, and how it keeps them; ``None``
    for an index of one language."""
    partitions = index._meta.partitions
    if partitions is not None:
        if not partitions.language:
            return None
        return _made(Kind.PARTITIONS, partitions.all(), partitions.default)
    for logical in index._translated.values():
        if logical.translation is not None:
            translation = logical.translation
            return _made(Kind.FIELDS, translation.languages, translation.default)
    field = index._fields.get(translations.LANGUAGE_FIELD)
    current = translations.source()
    if field is not None and field.object_language and current is not None:
        return _made(Kind.OBJECTS, current.languages(), current.default_language())
    return None


def _made(kind: Kind, codes: Iterable[str], default: str | None) -> IndexLanguages:
    listed = tuple(codes)
    default = default or (listed[0] if listed else None)
    return IndexLanguages(
        kind,
        tuple(Language(code, language_name(code), code == default) for code in listed),
    )
