"""Languages: a field per language in one document, from a translation
source the project's i18n package provides.

Projects keep translations their own way: a column per language
(``title_nl``, as django-modeltranslation and many in-house packages do),
a translations table (django-parler), an object per language (Wagtail).
The package that owns that registers a **translation source** once
(``register()``), and indexes follow it: a field whose source attribute
the source says is translated is stored per language, ``title_en``,
``title_nl``…, each analysed in its language, without the index naming a
language::

    class ProductIndex(sift.ModelIndex):
        title = sift.TextField(searchable=True)          # per language, if translated
        sku = sift.KeywordField(filterable=True)
        slogan = sift.TextField(translate=sift.Translate(languages=("en", "nl")))
        internal = sift.TextField(translate=False)        # never

Code keeps using ``ProductIndex.title``: a search runs in one language
(``search.language("nl")``, else the source's active one: the request's),
and everything naming ``title`` (text, filters, facets, sorting,
highlights) reads ``title_nl``. Text also reads the default language at a
lower weight (``fallback``), so a product without a Dutch title is still
found; results carry ``title`` in the search's language, else the
default's.

``Meta.translations = sift.Translations("partitions")`` stores an index per
language instead (``python_sift.schema.partitions``), and ``None`` turns translations off
for an index. When to use which: the docs (Languages).
"""

import copy
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from python_sift.exceptions import ConfigurationError
from python_sift.schema import dimensions
from python_sift.schema.fields import Field, TextField
from python_sift.schema.paths import read_path

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Source = str | Callable[[Any, str], Any]
"""Where a field's value in one language comes from: a pattern of
``{name}`` and ``{language}`` (an attribute path), or a function of the
object and the language."""


@runtime_checkable
class TranslationSource(Protocol):
    """What a project's i18n package tells sift, once (``register()``)."""

    def languages(self) -> Sequence[str]:
        """Every language the site has, e.g. ``("en", "nl")``."""
        ...

    def default_language(self) -> str:
        """What other languages fall back to."""
        ...

    def active_language(self) -> str | None:
        """The language of what's happening now (the request's)."""
        ...

    def translated_fields(self, cls: type) -> Collection[str]:
        """The attributes of ``cls``'s objects that hold a value per
        language (``title``); none for classes it doesn't translate."""
        ...

    def value(self, obj: Any, name: str, language: str) -> Any:
        """``obj``'s attribute ``name`` in ``language``, without falling back."""
        ...


@runtime_checkable
class ObjectLanguages(Protocol):
    """For i18n packages keeping an object per language (Wagtail's locales):
    each object's language. Indexes then store it, and searches find only
    the search's language's objects."""

    def language_of(self, obj: Any) -> str | None: ...

    def has_object_languages(self, cls: type) -> bool:
        """Whether ``cls``'s objects each have a language; sources serving
        several kinds of object may keep a language for some only."""
        ...


@runtime_checkable
class Activates(Protocol):
    """For sources whose objects read the active language themselves
    (``obj.title`` in Django's active language): make ``language`` active
    while an index per language prepares its documents."""

    def activate(self, language: str) -> AbstractContextManager[Any]: ...


class Columns:
    """The plain translation source: a column per language, ``title_nl``.

    ``languages`` are the site's; ``fields`` names the translated attributes
    per class (``{Product: ("title", "description")}``), or a function of the
    class; ``active`` gives the current language (django-sift: Django's).
    """

    def __init__(
        self,
        languages: Iterable[str],
        *,
        default: str | None = None,
        fields: Mapping[type, Collection[str]]
        | Callable[[type], Collection[str]]
        | None = None,
        pattern: str = "{name}_{language}",
        active: Callable[[], str | None] | None = None,
    ) -> None:
        self._languages = tuple(languages)
        if not self._languages:
            raise ConfigurationError(
                "A translation source needs at least one language."
            )
        self._default = default or self._languages[0]
        self._fields = fields
        self._pattern = pattern
        self._active = active

    def languages(self) -> Sequence[str]:
        return self._languages

    def default_language(self) -> str:
        return self._default

    def active_language(self) -> str | None:
        return self._active() if self._active is not None else None

    def translated_fields(self, cls: type) -> Collection[str]:
        given = self._fields
        if given is None:
            return ()
        if isinstance(given, Mapping):
            return next(
                (names for owner, names in given.items() if issubclass(cls, owner)), ()
            )
        return given(cls)

    def value(self, obj: Any, name: str, language: str) -> Any:
        return read_path(obj, self._pattern.format(name=name, language=language))


_source: TranslationSource | None = None
_version = 0


def register(source: TranslationSource | None) -> None:
    """Make ``source`` the project's translation source (``None``: none).
    i18n packages call it when they load (Django: in ``AppConfig.ready``)."""
    global _source, _version
    _source = source
    _version += 1


def source() -> TranslationSource | None:
    return _source


def version() -> int:
    """Changes whenever the source does, so indexes work their fields out again."""
    return _version


@dataclass(frozen=True)
class Translate:
    """A field's languages, where the source's don't fit: ``languages``
    (default: the source's), ``default``, ``source`` (a pattern such as
    ``"{name}__{language}"`` or a function of object and language; default:
    the translation source's), ``fallback``."""

    languages: tuple[str, ...] | None = None
    default: str | None = None
    source: Source | None = None
    fallback: float = 0.5


@dataclass(frozen=True)
class Translations:
    """How an index stores languages (``Meta.translations``): ``"fields"``,
    a field per language in one document (the default), or
    ``"partitions"``, an index per language. ``languages`` limits them;
    ``fallback`` is the default language's weight in other languages' text."""

    strategy: Literal["fields", "partitions"] = "fields"
    languages: tuple[str, ...] | None = None
    fallback: float = 0.5


@dataclass(frozen=True)
class Translation:
    """A translated field as an index uses it."""

    languages: tuple[str, ...]
    default: str
    source: Source | None = None
    """``None``: the translation source reads the values."""
    fallback: float = 0.5

    def resolve(self, requested: str | None) -> str:
        return resolve_language(requested, self.languages, self.default)


def resolve_language(
    requested: str | None, available: Collection[str], default: str
) -> str:
    """One of ``available`` for ``requested``: itself, as a locale
    ("pt_BR" is "pt-br") or its language ("nl-be" → "nl"), else ``default``."""
    if requested:
        code = requested.lower().replace("_", "-")
        for candidate in (code, code.split("-")[0]):
            if candidate in available:
                return candidate
    return default


def translation_for(
    index: type["Index"], name: str, declared: Field[Any]
) -> Translation | None:
    """Whether, and how, ``declared`` is stored per language in ``index``."""
    if declared.translate is False or declared.variant_of is not None:
        return None
    settings = index._meta.translations
    if settings is None and declared.translate is None:
        return None
    current = source()
    explicit = declared.translate if isinstance(declared.translate, Translate) else None
    if declared.translate is None:
        cls = index.translated_class()
        attribute = (declared.source or name).split(".")[0]
        if (
            current is None
            or cls is None
            or attribute not in current.translated_fields(cls)
        ):
            return None
    languages = (
        (explicit.languages if explicit else None)
        or (settings.languages if settings else None)
        or (tuple(current.languages()) if current is not None else ())
    )
    if not languages:
        raise ConfigurationError(
            f"{index._meta.name}.{name} is translated, but no languages are known: "
            "register a translation source, or give sift.Translate(languages=...)."
        )
    default = (explicit.default if explicit else None) or (
        current.default_language() if current is not None else None
    )
    if default not in languages:
        default = languages[0]
    # Where values come from: the field's own pattern or function, else the
    # translation source, else a column per language.
    given = explicit.source if explicit else None
    if given is None and current is None:
        given = "{name}_{language}"
    return Translation(
        tuple(languages),
        default,
        given,
        explicit.fallback if explicit else (settings.fallback if settings else 0.5),
    )


def language_fields(
    name: str, logical: Field[Any], translation: Translation
) -> dict[str, Field[Any]]:
    """The stored fields a translated field becomes, by name."""
    attribute = logical.source or name

    def adjust(stored: Field[Any], language: str) -> None:
        stored.translated_from = (name, language)
        if language != translation.default:
            stored.null = True  # a value not translated yet is normal
        inner = stored.element
        if isinstance(inner, TextField) and not inner.language:
            inner.language = language
        given = translation.source
        if isinstance(given, str):
            stored.source = given.format(name=name, language=language)
        else:
            stored.source = None
            stored.reader = reader(given, attribute, language)

    return dimensions.per_key_fields(name, logical, translation.languages, adjust)


def reader(
    reader: Callable[[Any, str], Any] | None, attribute: str, language: str
) -> Callable[[Any], Any]:
    def extract(obj: Any) -> Any:
        if reader is not None:
            return reader(obj, language)
        current = source()
        if current is None:
            raise ConfigurationError("The translation source is gone; register one.")
        return current.value(obj, attribute, language)

    return extract


def expand(
    index: type["Index"], declared: Mapping[str, Field[Any]]
) -> tuple[dict[str, Field[Any]], dict[str, Field[Any]]]:
    """``index``'s stored fields, and its translated fields by their own
    name: each translated field becomes a field per language (unless the
    index stores an index per language, which reads one language each)."""
    settings = index._meta.translations
    if settings is not None and settings.strategy == "partitions":
        return dict(declared), {}
    stored: dict[str, Field[Any]] = {}
    translated: dict[str, Field[Any]] = {}
    for name, field in declared.items():
        translation = translation_for(index, name, field)
        if translation is None:
            varying = dimensions.varying_for(index, name, field)
            if varying is None:
                stored[name] = field
                continue
            # A value per customer group, warehouse… (sift.schema.dimensions).
            logical = copy.copy(field)
            logical.varying = varying
            translated[name] = logical
            stored.update(dimensions.key_fields(name, logical, varying))
            continue
        logical = copy.copy(field)
        logical.translation = translation
        translated[name] = logical
        stored.update(language_fields(name, logical, translation))
    language = _language_field(index, stored)
    if language is not None:
        stored[language.name] = language
    return stored, translated


LANGUAGE_FIELD = "language"
"""Where indexes of objects that each have one language store it."""


def _language_field(
    index: type["Index"], stored: Mapping[str, Field[Any]]
) -> Field[Any] | None:
    """For sources keeping an object per language: a field holding each
    object's language, unless the index has one by that name."""
    current = source()
    cls = index.translated_class()
    if (
        not isinstance(current, ObjectLanguages)
        or cls is None
        or LANGUAGE_FIELD in stored
        or index._meta.translations is None
        or not current.has_object_languages(cls)
    ):
        return None
    from python_sift.schema.fields import KeywordField

    field = KeywordField(null=True, filterable=True)
    field.name = LANGUAGE_FIELD
    field.reader = current.language_of
    field.object_language = True
    return field


_language: ContextVar[str | None] = ContextVar("sift_language", default=None)


@contextmanager
def using(language: str | None) -> Generator[None]:
    """Searches inside the block run in ``language`` unless they say otherwise."""
    token = _language.set(language)
    try:
        yield
    finally:
        _language.reset(token)


def active() -> str | None:
    """The language searches run in when they don't name one: ``using()``'s,
    else the translation source's."""
    current = source()
    return _language.get() or (
        current.active_language() if current is not None else None
    )


class Combined:
    """Several translation sources as one, for projects with more than one
    i18n package (django-modeltranslation for products, Wagtail for pages):
    each class is translated by the first source that translates it; the
    first source gives the languages."""

    def __init__(self, *sources: TranslationSource) -> None:
        if not sources:
            raise ConfigurationError("Combined() needs at least one source.")
        self.sources = sources

    def languages(self) -> Sequence[str]:
        return self.sources[0].languages()

    def default_language(self) -> str:
        return self.sources[0].default_language()

    def active_language(self) -> str | None:
        return self.sources[0].active_language()

    def _owner(self, cls: type) -> TranslationSource | None:
        return next((s for s in self.sources if s.translated_fields(cls)), None)

    def translated_fields(self, cls: type) -> Collection[str]:
        owner = self._owner(cls)
        return owner.translated_fields(cls) if owner is not None else ()

    def value(self, obj: Any, name: str, language: str) -> Any:
        # Fields no source translates (marked translate=True) read the last's.
        owner = self._owner(type(obj)) or self.sources[-1]
        return owner.value(obj, name, language)

    def language_of(self, obj: Any) -> str | None:
        for found in self.sources:
            if isinstance(found, ObjectLanguages) and found.has_object_languages(
                type(obj)
            ):
                return found.language_of(obj)
        return None

    def has_object_languages(self, cls: type) -> bool:
        return any(
            isinstance(found, ObjectLanguages) and found.has_object_languages(cls)
            for found in self.sources
        )
