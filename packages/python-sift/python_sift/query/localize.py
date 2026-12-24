"""Searches reading an index's translated and varying fields
(``python_sift.schema.translations``, ``python_sift.schema.dimensions``) and its
normalized keyword fields (``python_sift.text.normalizers``).

Code names the field as declared (``title``, ``price``); before a search
is compiled, ``localize()`` points each use at the stored field of the
search's language or dimension key (``title_nl``, ``price_wholesale``) and
``normalize()`` normalizes the values compared with normalized fields.
``delocalize()`` turns results back into the declared names.
"""

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import InvalidSearch
from python_sift.query.nodes import AnyOf, FieldBoost, Node, TextNode, transform
from python_sift.query.ranking import ProximityBoost, map_conditions
from python_sift.results import FacetResults
from python_sift.schema import dimensions, translations
from python_sift.schema.dimensions import keyed_name

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index
    from python_sift.text.normalizers import Normalizer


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
            raise InvalidSearch(self.unpicked[name])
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
        """``node`` (a query node, a facet, a sort or a boost) with its
        translated field names in the search's language."""
        if isinstance(node, Node):
            return transform(node, self._own_names)
        if isinstance(node, ProximityBoost) and node.field in self.fallbacks:
            node = replace(node, fallback=self.fallbacks[node.field][0])
        return self._own_names(node)

    def _own_names(self, node: Any) -> Any:
        """``node``'s own field names in the search's language; its child
        nodes are left to ``transform``."""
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
        return replace(node, **changes) if changes else node


def localized(
    index: type["Index"],
    language: str | None,
    within: Mapping[str, str] | None = None,
) -> Localized | None:
    """How ``index``'s searches in ``language`` (else the active one), and
    with ``within``'s keys for dimensions, read its translated and varying
    fields; ``None`` when it has none."""
    translated_fields = index._translated
    if not translated_fields:
        return None
    requested = language or translations.active()
    names: dict[str, str] = {}
    fallbacks: dict[str, tuple[str, float]] = {}
    languages: dict[str, str] = {}
    unpicked: dict[str, str] = {}
    for name, logical in translated_fields.items():
        if logical.varying is not None:
            varying = logical.varying
            for other in varying.keys:
                languages[keyed_name(name, other)] = name
            try:
                key = dimensions.chosen_key(varying, within or {}, index._meta.name)
            except InvalidSearch as exc:
                unpicked[name] = str(exc)
                continue
            names[name] = keyed_name(name, key)
            continue
        translation = logical.translation
        assert translation is not None  # translated, as it doesn't vary
        chosen = translation.resolve(requested)
        names[name] = keyed_name(name, chosen)
        for code in translation.languages:
            languages[keyed_name(name, code)] = name
        if chosen != translation.default and translation.fallback > 0:
            fallbacks[name] = (
                keyed_name(name, translation.default),
                translation.fallback,
            )
    return Localized(names, fallbacks, languages, index.searchable_fields(), unpicked)


def localize(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` reading translated fields in its language: names of
    translated fields become the stored field of that language, everywhere;
    an index of objects that each have one language finds only that
    language's."""
    spec = _one_language(index, spec)
    found = localized(index, spec.language, dict(spec.dimension_keys))
    if found is None:
        return spec
    return replace(
        spec,
        query=found.node(spec.query) if spec.query is not None else None,
        filters=tuple(found.node(f) for f in spec.filters),
        facets=tuple(found.node(f) for f in spec.facets),
        sort=tuple(found.node(s) for s in spec.sort),
        boosts=map_conditions((found.node(b) for b in spec.boosts), found.node),
        highlight=tuple(found._name(name) for name in spec.highlight),
        collapse=found._name(spec.collapse) if spec.collapse else None,
        fields=_stored_fields(spec.fields, found),
    )


def search_language(index: type["Index"], spec: "SearchSpec | None") -> str | None:
    """The language a search of ``index`` reads its text in, for rules
    that differ per language (synonyms, stopwords): a language partition's
    own; for translated fields, or objects that each have a language, the
    search's (else the active one) as the index has it; ``None`` for an
    index without languages, or, with no search, one holding several."""
    base = index._partition_of or index
    partitions = base._meta.partitions
    if index._partition_of is not None and partitions is not None:
        return index.partition if partitions.language else None
    if spec is None:
        return None
    requested = spec.language or translations.active()
    for logical in index._translated.values():
        if logical.translation is not None:
            return logical.translation.resolve(requested)
    field = index._fields.get(translations.LANGUAGE_FIELD)
    current = translations.source()
    if field is not None and field.object_language and current is not None:
        return translations.resolve_language(
            requested, tuple(current.languages()), current.default_language()
        )
    return None


def _one_language(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    field = index._fields.get(translations.LANGUAGE_FIELD)
    current = translations.source()
    if field is None or not field.object_language or current is None:
        return spec
    chosen = translations.resolve_language(
        spec.language or translations.active(),
        tuple(current.languages()),
        current.default_language(),
    )
    return replace(
        spec, filters=(*spec.filters, AnyOf(translations.LANGUAGE_FIELD, (chosen,)))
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
    found = localized(index, spec.language, dict(spec.dimension_keys))
    if found is None:
        return results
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


def normalize(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` comparing normalized fields with normalized values."""
    normalizers: dict[str, Normalizer] = {
        name: found
        for name, declared in index.get_fields().items()
        if (found := getattr(declared.element, "normalizer", None)) is not None
    }
    if not normalizers:
        return spec

    def normalized(node: Any) -> Any:
        found = normalizers.get(getattr(node, "field", None))
        if found is None or not is_dataclass(node):
            return node
        changes = {
            item.name: _normalized_values(found, getattr(node, item.name))
            for item in fields(node)
            if item.name in ("value", "values", "selected")
        }
        return replace(node, **changes) if changes else node

    return replace(
        spec,
        query=transform(spec.query, normalized) if spec.query is not None else None,
        filters=tuple(transform(node, normalized) for node in spec.filters),
        facets=tuple(normalized(facet) for facet in spec.facets),
        boosts=map_conditions(spec.boosts, lambda node: transform(node, normalized)),
    )


def _normalized_values(normalizer: "Normalizer", value: Any) -> Any:
    if isinstance(value, tuple):
        return tuple(normalizer(item) for item in value)
    return normalizer(value)
