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
language instead (``sift.schema.partitions``), and ``None`` turns translations off
for an index. When to use which: the docs (Languages).
"""

import copy
import dataclasses
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from sift.exceptions import ConfigurationError
from sift.query.nodes import FieldBoost, Node, TextNode
from sift.schema import dimensions
from sift.schema.fields import Field, ListField, TextField

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.results import Results
    from sift.schema.index import Index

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
        return _read(obj, self._pattern.format(name=name, language=language))


def _read(obj: Any, path: str) -> Any:
    value = obj
    for part in path.split("."):
        if value is None:
            return None
        value = (
            value.get(part)
            if isinstance(value, Mapping)
            else getattr(value, part, None)
        )
    return value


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

    def field_name(self, name: str, language: str) -> str:
        return f"{name}_{language}"

    def resolve(self, requested: str | None) -> str:
        """One of the languages for ``requested`` ("nl-be" → "nl"), else the
        default."""
        if requested:
            code = requested.lower().replace("_", "-")
            if code in self.languages:
                return code
            primary = code.split("-")[0]
            if primary in self.languages:
                return primary
        return self.default


def settings_of(index: type["Index"]) -> Translations | None:
    """The index's ``Meta.translations``: ``None`` when it turned them off."""
    return index._meta.translations


def translation_for(
    index: type["Index"], name: str, declared: Field[Any]
) -> Translation | None:
    """Whether, and how, ``declared`` is stored per language in ``index``."""
    if declared.translate is False or declared.variant_of is not None:
        return None
    settings = settings_of(index)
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
    made: dict[str, Field[Any]] = {}
    attribute = logical.source or name
    for language in translation.languages:
        stored = copy.deepcopy(logical)
        stored.translate = False
        stored.translation = None
        stored.name = translation.field_name(name, language)
        stored.translated_from = (name, language)
        if language != translation.default:
            stored.null = True  # a value not translated yet is normal
        inner = stored.inner if isinstance(stored, ListField) else stored
        if isinstance(inner, TextField) and not inner.language:
            inner.language = language
        given = translation.source
        if isinstance(given, str):
            stored.source = given.format(name=name, language=language)
        else:
            stored.source = None
            stored.extract = reader(given, attribute, language)  # ty: ignore[invalid-assignment]
        made[stored.name] = stored
    return made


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
    settings = settings_of(index)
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
        or settings_of(index) is None
        or not _per_object(current, cls)
    ):
        return None
    from sift.schema.fields import KeywordField

    field = KeywordField(null=True, filterable=True)
    field.name = LANGUAGE_FIELD
    field.extract = lambda obj: current.language_of(obj)
    setattr(field, "object_language", True)  # noqa: B010 - marks the field for localize()
    return field


def _per_object(current: Any, cls: type) -> bool:
    check = getattr(current, "has_object_languages", None)
    return bool(check(cls)) if callable(check) else True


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


@dataclass(frozen=True)
class Localized:
    """How one search reads an index's translated fields."""

    names: Mapping[str, str]
    """Logical name → the stored field in the search's language."""
    fallbacks: Mapping[str, tuple[str, float]]
    """Logical name → the default language's field and its weight, when it
    differs from the search's."""
    languages: Mapping[str, str]
    """Stored field → logical name, for every language."""
    searchable: tuple[FieldBoost, ...] = ()
    """What text nodes without fields of their own read: the index's
    searchable fields, which the search's language narrows."""
    unpicked: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """Varying fields whose dimension the search didn't pick a key for, and
    why that's needed; using one fails, leaving them alone doesn't."""

    def _name(self, name: str) -> str:
        if name in self.unpicked:
            raise ConfigurationError(self.unpicked[name])
        return self.names.get(name, name)

    def text_fields(self, boosts: tuple[FieldBoost, ...]) -> tuple[FieldBoost, ...]:
        """Text fields in the search's language, with the default's as a
        fallback; a list naming several languages of a field keeps those two."""
        logical_in = {
            self.languages[b.field] for b in boosts if b.field in self.languages
        }
        found: list[FieldBoost] = []
        for boost in boosts:
            if boost.field in self.names:
                found.append(FieldBoost(self.names[boost.field], boost.boost))
                if boost.field in self.fallbacks:
                    other, weight = self.fallbacks[boost.field]
                    found.append(FieldBoost(other, boost.boost * weight))
            elif (
                boost.field in self.languages
                and self.languages[boost.field] in logical_in
            ):
                logical = self.languages[boost.field]
                if boost.field == self.names[logical]:
                    found.append(boost)
                elif (
                    logical in self.fallbacks
                    and boost.field == self.fallbacks[logical][0]
                ):
                    found.append(
                        FieldBoost(
                            boost.field, boost.boost * self.fallbacks[logical][1]
                        )
                    )
            else:
                found.append(boost)
        return tuple(dict.fromkeys(found))

    def node(self, node: Any) -> Any:
        """``node`` with its translated field names in the search's language."""
        if not is_dataclass(node):
            return node
        changes: dict[str, Any] = {}
        for item in fields(node):
            value = getattr(node, item.name)
            if (
                item.name == "field"
                and isinstance(value, str)
                and (value in self.names or value in self.unpicked)
            ):
                changes["field"] = self._name(value)
            elif item.name == "fields" and isinstance(node, TextNode) and not value:
                # Every searchable field: narrowed to the search's language.
                changes["fields"] = self.text_fields(self.searchable)
            elif (
                item.name == "fields"
                and isinstance(node, Node)
                and isinstance(value, tuple)
                and all(isinstance(v, FieldBoost) for v in value)
                and value
            ):
                mapped = (
                    self.text_fields(value)
                    if isinstance(node, TextNode)
                    else tuple(
                        FieldBoost(self.names.get(v.field, v.field), v.boost)
                        for v in value
                    )
                )
                if mapped != value:
                    changes["fields"] = mapped
            elif isinstance(value, Node):
                mapped = self.node(value)
                if mapped is not value:
                    changes[item.name] = mapped
            elif (
                isinstance(value, tuple)
                and value
                and all(isinstance(v, Node) for v in value)
            ):
                mapped_children = tuple(self.node(v) for v in value)
                if any(a is not b for a, b in zip(mapped_children, value, strict=True)):
                    changes[item.name] = mapped_children
        return replace(node, **changes) if changes else node


def localized(
    index: type["Index"],
    language: str | None,
    within: Mapping[str, str] | None = None,
) -> Localized | None:
    """How ``index``'s searches in ``language`` (else the active one), and
    with ``within``'s keys for dimensions, read its translated and varying
    fields; ``None`` when it has none."""
    translated_fields = getattr(index, "_translated", {})
    if not translated_fields:
        return None
    requested = language or active()
    names: dict[str, str] = {}
    fallbacks: dict[str, tuple[str, float]] = {}
    languages: dict[str, str] = {}
    unpicked: dict[str, str] = {}
    for name, logical in translated_fields.items():
        if logical.varying is not None:
            varying = logical.varying
            for other in varying.keys:
                languages[varying.field_name(name, other)] = name
            try:
                key = dimensions.chosen_key(varying, within or {}, index._meta.name)
            except ConfigurationError as exc:
                unpicked[name] = str(exc)
                continue
            names[name] = varying.field_name(name, key)
            for other in varying.keys:
                languages[varying.field_name(name, other)] = name
            continue
        translation = logical.translation
        chosen = translation.resolve(requested)
        names[name] = translation.field_name(name, chosen)
        for code in translation.languages:
            languages[translation.field_name(name, code)] = name
        if chosen != translation.default and translation.fallback > 0:
            fallbacks[name] = (
                translation.field_name(name, translation.default),
                translation.fallback,
            )
    return Localized(names, fallbacks, languages, index.searchable_fields(), unpicked)


def localize(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` reading translated fields in its language: names of
    translated fields become the stored field of that language, everywhere;
    an index of objects that each have one language finds only that
    language's."""
    spec = _one_language(index, spec)
    found = localized(index, spec.language, dict(spec.within))
    if found is None:
        return spec
    return replace(
        spec,
        query=found.node(spec.query) if spec.query is not None else None,
        filters=tuple(found.node(f) for f in spec.filters),
        facets=tuple(found.node(f) for f in spec.facets),
        sort=tuple(found.node(s) for s in spec.sort),
        boosts=tuple(found.node(b) for b in spec.boosts),
        highlight=tuple(found._name(name) for name in spec.highlight),
        collapse=found._name(spec.collapse) if spec.collapse else None,
        fields=_stored_fields(spec.fields, found),
    )


def _one_language(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    field = index._fields.get(LANGUAGE_FIELD)
    current = source()
    if field is None or not getattr(field, "object_language", False) or current is None:
        return spec
    from sift.query.nodes import AnyOf

    known = Translation(tuple(current.languages()), current.default_language())
    chosen = known.resolve(spec.language or active())
    return replace(spec, filters=(*spec.filters, AnyOf(LANGUAGE_FIELD, (chosen,))))


def _stored_fields(
    names: tuple[str, ...] | None, found: Localized
) -> tuple[str, ...] | None:
    if names is None:
        return None
    stored: list[str] = []
    for name in names:
        if name in found.names:
            stored.append(found.names[name])
            if name in found.fallbacks:
                stored.append(found.fallbacks[name][0])
        else:
            stored.append(name)
    return tuple(dict.fromkeys(stored))


def delocalize(
    index: type["Index"], spec: "SearchSpec", results: "Results[Any]"
) -> "Results[Any]":
    """Results under the translated fields' own names: facets keyed by
    ``category``, documents and highlights carrying ``title`` in the
    search's language (else the default's)."""
    found = localized(index, spec.language, dict(spec.within))
    if found is None:
        return results
    from sift.results import FacetResults

    back = {stored: name for name, stored in found.names.items()}
    facets = FacetResults(
        {back.get(key, key): value for key, value in results.facets.items()}
    )
    hits = []
    for hit in results.hits:
        data = hit.doc._data
        for name, stored in found.names.items():
            value = data.get(stored)
            if value in (None, "", []) and name in found.fallbacks:
                value = data.get(found.fallbacks[name][0])
            if value is not None:
                data[name] = value
        named = {
            back[key]: parts
            for key, parts in hit.highlights.items()
            if key in back and back[key] not in hit.highlights
        }
        hits.append(
            replace(hit, highlights={**hit.highlights, **named}) if named else hit
        )
    return replace(results, facets=facets, hits=type(results.hits)(hits))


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
            if isinstance(found, ObjectLanguages) and _per_object(found, type(obj)):
                return found.language_of(obj)
        return None

    def has_object_languages(self, cls: type) -> bool:
        return any(
            isinstance(found, ObjectLanguages) and _per_object(found, cls)
            for found in self.sources
        )
