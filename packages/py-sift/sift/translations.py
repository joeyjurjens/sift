"""Translated fields: every language's value in the same document.

    class ProductIndex(sift.ModelIndex):
        title = sift.translated(
            sift.TextField(searchable=True), languages=("en", "nl", "de")
        )
        category = sift.translated(
            sift.KeywordField(filterable=True, facetable=True), languages=("en", "nl")
        )

The index stores ``title_en``, ``title_nl`` and ``title_de``, each a field
of its own in its language (stemming, stopwords), read from the object's
``title_en``, ``title_nl``… by default (columns per language, as
django-modeltranslation and similar packages make them; ``source=`` takes
another pattern, or a function of the object and the language).

Code keeps using ``ProductIndex.title``: a search runs in one language
(``search.language("nl")``, else the active one: Django's for the
request), and everything naming ``title``, text, filters, facets, sorting,
highlights, reads ``title_nl``. Text also reads the default language at a
lower weight (``fallback``), so a product without a Dutch title is still
found; results carry ``title`` in the search's language, falling back to
the default's.

The other way to serve several languages is an index per language; see
the docs (Languages) for when to use which.
"""

import copy
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import TYPE_CHECKING, Any

from sift.exceptions import ConfigurationError
from sift.fields import Field, ListField, TextField
from sift.query.nodes import FieldBoost, Node, TextNode

if TYPE_CHECKING:
    from sift.index import Index
    from sift.query.search import SearchSpec
    from sift.results import Results

type Source = str | Callable[[Any, str], Any]
"""Where each language's value comes from: a pattern of ``{name}`` and
``{language}`` (an attribute path), or a function of the object and the
language."""


@dataclass(frozen=True)
class Translation:
    languages: tuple[str, ...]
    default: str
    source: Source = "{name}_{language}"
    fallback: float = 0.5
    """The weight of the default language's text, relative to the search's
    language, when they differ; 0 searches only the search's language."""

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


def translated[F: Field[Any]](
    field: F,
    *,
    languages: Iterable[str],
    default: str | None = None,
    source: Source = "{name}_{language}",
    fallback: float = 0.5,
) -> F:
    """``field`` in each of ``languages``; see the module docs. ``default``
    (the first language unless given) is what searches in other languages
    fall back to."""
    codes = tuple(languages)
    if not codes:
        raise ConfigurationError("A translated field needs at least one language.")
    chosen = default or codes[0]
    if chosen not in codes:
        raise ConfigurationError(
            f"The default language {chosen!r} isn't one of {', '.join(codes)}."
        )
    if field.variant_of is not None:
        raise ConfigurationError("A variant can't be translated; translate its field.")
    field.translation = Translation(codes, chosen, source, fallback)
    return field


def language_fields(name: str, logical: Field[Any]) -> dict[str, Field[Any]]:
    """The stored fields a translated field becomes, by name."""
    translation = logical.translation
    assert translation is not None
    made: dict[str, Field[Any]] = {}
    for language in translation.languages:
        stored = copy.deepcopy(logical)
        stored.translation = None
        stored.name = translation.field_name(name, language)
        stored.translated_from = (name, language)
        if language != translation.default:
            stored.null = True  # a value not translated yet is normal
        inner = stored.inner if isinstance(stored, ListField) else stored
        if isinstance(inner, TextField) and not inner.language:
            inner.language = language
        if callable(translation.source):
            read = translation.source

            def extract(obj: Any, read: Any = read, language: str = language) -> Any:
                return read(obj, language)

            stored.extract = extract
        else:
            stored.source = translation.source.format(name=name, language=language)
        made[stored.name] = stored
    return made


_language: ContextVar[str | None] = ContextVar("sift_language", default=None)

current: Callable[[], str | None] | None = None
"""The active language where nothing set one: integrations point it at
theirs (django-sift: the request's, ``get_language()``)."""


@contextmanager
def using(language: str | None) -> Generator[None]:
    """Searches inside the block run in ``language`` unless they say otherwise."""
    token = _language.set(language)
    try:
        yield
    finally:
        _language.reset(token)


def active() -> str | None:
    """The language searches run in when they don't name one."""
    return _language.get() or (current() if current is not None else None)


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
            if item.name == "field" and isinstance(value, str) and value in self.names:
                changes["field"] = self.names[value]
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


def localized(index: type["Index"], language: str | None) -> Localized | None:
    """How ``index``'s searches in ``language`` (else the active one) read
    its translated fields; ``None`` when it has none."""
    translated_fields = getattr(index, "_translated", {})
    if not translated_fields:
        return None
    requested = language or active()
    names: dict[str, str] = {}
    fallbacks: dict[str, tuple[str, float]] = {}
    languages: dict[str, str] = {}
    for name, logical in translated_fields.items():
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
    return Localized(names, fallbacks, languages, index.searchable_fields())


def localize(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` reading translated fields in its language: names of
    translated fields become the stored field of that language, everywhere."""
    found = localized(index, spec.language)
    if found is None:
        return spec
    rename = found.names
    return replace(
        spec,
        query=found.node(spec.query) if spec.query is not None else None,
        filters=tuple(found.node(f) for f in spec.filters),
        facets=tuple(found.node(f) for f in spec.facets),
        sort=tuple(found.node(s) for s in spec.sort),
        boosts=tuple(found.node(b) for b in spec.boosts),
        highlight=tuple(rename.get(name, name) for name in spec.highlight),
        collapse=rename.get(spec.collapse, spec.collapse) if spec.collapse else None,
        fields=_stored_fields(spec.fields, found),
    )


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
    found = localized(index, spec.language)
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
