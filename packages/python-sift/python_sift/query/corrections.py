"""Spelling suggestions that are known to find something.

``python_sift.query.spelling`` corrects each word on its own, so the words
it picks may never occur together, or only in documents the search's
filters leave out. A verified suggestion is searched for first, as the
search it corrects would: the same query with other words, the same
filters, ticked facet values, language, partition, backend and rewriters.

A suggestion is given when that search has a hit nobody pinned there, and
each corrected word is in a document the search may show. A hit alone
doesn't prove the words: a search for any of them finds a document with
one, while another may only be in documents the filters leave out, and
suggesting it would tell what those hold. The words are read from the hits;
only one they don't show costs a search of its own.
"""

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps
from python_sift.exceptions import InvalidSearch
from python_sift.query import keywords, localize, picking
from python_sift.query.nodes import (
    Autocomplete,
    FieldBoost,
    Match,
    Node,
    Phrase,
    Pinned,
    TextNode,
    ValueMatch,
    transform,
)
from python_sift.schema import dimensions, translations
from python_sift.text.readers import plain_words

if TYPE_CHECKING:
    from python_sift.query.search import Search, SearchSpec
    from python_sift.query.spelling import Suggestion
    from python_sift.results import Hit, Results
    from python_sift.schema.index import Index

NO_LANGUAGE = "und"
"""BCP 47's "undetermined": no index has it, so every field reads its default."""


def remembered[I: "Index"](
    search: "Search[I]", index: type[I], alias: str
) -> "Search[I]":
    """``search`` with what it took from its surroundings written down: the
    partition (``index``) and backend it ran on, the language and dimension
    keys it read, defaults included. It then finds the same wherever it
    runs again."""
    picked = dict(search.spec.dimension_keys)
    keys = dict(picked)
    for logical in index._translated.values():
        varying = logical.varying
        if varying is None:
            continue
        try:
            keys[varying.dimension] = dimensions.chosen_key(
                varying, picked, index._meta.name
            )
        except InvalidSearch:
            continue  # not picked, so the search doesn't read the field
    spec = replace(
        search.spec,
        language=_language(index, search.spec),
        dimension_keys=tuple(sorted(keys.items())),
    )
    return replace(search, index=index, spec=spec, alias=alias)


def _language(index: type["Index"], spec: "SearchSpec") -> str | None:
    """The language ``spec`` is read in; without one asked for or active,
    the default, which would otherwise give way to a language active later."""
    requested = spec.language or translations.active()
    if requested:
        return requested
    defaults = {
        logical.translation.default
        for logical in index._translated.values()
        if logical.translation is not None
    }
    field = index._fields.get(translations.LANGUAGE_FIELD)
    source = translations.source()
    if field is not None and field.object_language and source is not None:
        defaults.add(source.default_language())
    chosen = localize.search_language(index, spec)
    # Fields can each have a default of their own, which no language names.
    return NO_LANGUAGE if defaults - {chosen} else chosen


def candidate(search: "Search[Any]", text: str) -> Steps["Suggestion | None"]:
    backend = search.get_backend()
    fields = _read_fields(search)
    return (
        yield Call(
            lambda: backend.suggest(search.index, text, fields),
            lambda: backend.asuggest(search.index, text, fields),
        )
    )


def verified(search: "Search[Any]", text: str) -> Steps["Suggestion | None"]:
    """``text``, what ``search`` looks for, corrected; ``None`` when nothing
    needs correcting or ``search`` doesn't bear the correction out."""
    search = replace(search, index=search.stored_index())
    suggestion = yield from candidate(search, text)
    if suggestion is None:
        return None
    corrected = with_text(search, suggestion.text)
    return suggestion if (yield from borne_out(corrected, suggestion)) else None


def borne_out(
    search: "Search[Any]",
    suggestion: "Suggestion",
    found: "Results[Any] | None" = None,
) -> Steps[bool]:
    """Whether ``search``, already looking for ``suggestion``, has a hit
    that isn't only pinned there, and may show each corrected word.
    ``found`` is what it found, when it ran."""
    fields = _read_fields(search)
    words = set(suggestion.corrections.values())
    matched = False
    if found is not None:
        pinned = _pinned(found.spec.query)
        matched = any(hit.id not in pinned for hit in found.hits)
        words -= _shown(found.hits, fields)
        if matched and not words:
            return True

    backend = search.get_backend()
    running = _as_run(search)
    rewritten = yield Call(running.rewritten, running.arewritten)
    check = _cheapest(search, rewritten, fields)

    def searched(spec: "SearchSpec") -> Call["Results[Any]"]:
        return Call(
            lambda: backend.execute(search.index, spec),
            lambda: backend.aexecute(search.index, spec),
        )

    if not matched:
        results = yield searched(check)
        if not results.hits:
            return False
        words -= _shown(results.hits, fields)
    # A phrase, as engines that forgive typos or know synonyms take its
    # words literally.
    literal = Phrase if backend.features.has(Feature.TEXT_PHRASE) else Match
    boosts = tuple(FieldBoost(name) for name in fields)
    for word in sorted(words):
        lookup = keywords.whole_values(
            search.index, replace(check, query=literal(word, boosts)), backend
        )
        results = yield searched(lookup)
        if word not in _shown(results.hits, fields):
            return False
    return True


def _pinned(query: Node | None) -> set[str]:
    if query is None:
        return set()
    return {
        doc_id
        for node in query.walk()
        if isinstance(node, Pinned)
        for doc_id in node.ids
    }


def _shown(hits: "Iterable[Hit[Any]]", fields: list[str]) -> set[str]:
    """The words the hits have in ``fields``."""
    return {
        word
        for hit in hits
        for name in fields
        for word in plain_words(hit.doc._data.get(name))
    }


def _read_fields(search: "Search[Any]") -> list[str]:
    """The stored fields the search's text is matched against: a word found
    only in another field is as good as misspelled."""
    index, spec = search.index, search.spec
    searchable = [boost.field for boost in index.searchable_fields()]
    if spec.query is None:
        return searchable
    found = localize.localized(index, spec.language, dict(spec.dimension_keys))
    query = found.node(spec.query) if found is not None else spec.query
    names: dict[str, None] = {}
    for node in query.walk():
        if isinstance(node, ValueMatch):
            names[node.field] = None
        elif isinstance(node, TextNode):
            boosts = node.fields or (
                index.autocomplete_fields()
                if isinstance(node, Autocomplete)
                else index.searchable_fields()
            )
            names.update(dict.fromkeys(boost.field for boost in boosts))
    return [name for name in names if name in searchable] or searchable


def with_text[I: "Index"](search: "Search[I]", text: str) -> "Search[I]":
    """``search`` looking for ``text`` from its first page, its fields,
    filters and options kept."""

    def worded(node: Node) -> Node:
        if isinstance(node, TextNode):
            return replace(node, text=text)
        if isinstance(node, ValueMatch):
            return replace(node, text=text, value=text.strip())
        return node

    query = search.spec.query
    spec = replace(
        search.spec,
        query=transform(query, worded) if query is not None else None,
        page=1,
        after=None,
        after_sort="",
        snapshot=None,
    )
    return replace(search, spec=spec)


def _as_run(search: "Search[Any]") -> "Search[Any]":
    """The search ``search.execute()`` takes its hits from, which is what
    rewriters are given."""
    plan = picking.plan(search)
    return plan.main if plan is not None else search


def _cheapest(
    search: "Search[Any]", spec: "SearchSpec", fields: list[str]
) -> "SearchSpec":
    """The cheapest spec that tells whether ``spec``, already rewritten,
    finds anything, returning the text in ``fields``. Rewriters may go by
    the facets, sort or pins, so those are only left out here."""
    from python_sift.query.search import stored_names

    if spec.query is not None:
        # Pinned documents are there whatever the text is, so they say
        # nothing about it.
        query = transform(
            spec.query, lambda node: node.query if isinstance(node, Pinned) else node
        )
        spec = replace(spec, query=query)
    spec = replace(spec, page_size=1)
    if not spec.native:
        return replace(
            spec,
            filters=(*spec.filters, *picking.selection_filters(spec)),
            facets=(),
            pick_within=(),
            sort=(),
            boosts=(),
            collapse=None,
            highlight=(),
            snippets=None,
            fields=stored_names(search.index, fields),
        )
    # A hook edits the request it was written for, which may be its facets,
    # sort or highlights: they stay. Boosts the engine can't apply never
    # reach the request, and would have sift fetch every match to rank it.
    if search.get_backend().features.support(Feature.RANKING_BOOST) is not (
        Support.NATIVE
    ):
        spec = replace(spec, boosts=())
    return spec
