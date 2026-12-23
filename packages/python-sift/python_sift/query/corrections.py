"""Spelling suggestions that are known to find something.

``python_sift.query.spelling`` corrects each word on its own, so the words
it picks may never occur together, or only in documents the search's
filters leave out. A verified suggestion is searched for first, as the
search it corrects would: the same query with other words, the same
filters, ticked facet values, language, partition, backend and rewriters.
Only a suggestion with a hit is given.
"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import Call, Steps
from python_sift.exceptions import InvalidSearch
from python_sift.query import localize, picking
from python_sift.query.nodes import (
    Autocomplete,
    Node,
    Pinned,
    TextNode,
    ValueMatch,
    transform,
)
from python_sift.schema import dimensions, translations

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.query.spelling import Suggestion
    from python_sift.schema.index import Index


def remembered[I: "Index"](
    search: "Search[I]", index: type[I], alias: str
) -> "Search[I]":
    """``search`` with what it took from its surroundings written down: the
    partition (``index``) and backend it ran on, the active language and
    dimension keys. It then finds the same wherever it runs again."""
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
        language=search.spec.language or translations.active(),
        dimension_keys=tuple(sorted(keys.items())),
    )
    return replace(search, index=index, spec=spec, alias=alias)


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
    needs correcting or ``search`` finds nothing for the corrected text."""
    search = replace(search, index=search.stored_index())
    backend = search.get_backend()
    suggestion = yield from candidate(search, text)
    if suggestion is None:
        return None
    check = _check(search, suggestion.text)
    spec = yield Call(check.rewritten, check.arewritten)
    results = yield Call(
        lambda: backend.execute(check.index, spec),
        lambda: backend.aexecute(check.index, spec),
    )
    return suggestion if results.hits else None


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


def with_text(query: Node | None, text: str) -> Node | None:
    """``query`` looking for ``text``, its fields and options kept."""
    # Pinned documents are there whatever the text is, so they say nothing
    # about it.
    while isinstance(query, Pinned):
        query = query.query

    def worded(node: Node) -> Node:
        if isinstance(node, TextNode):
            return replace(node, text=text)
        if isinstance(node, ValueMatch):
            return replace(node, text=text, value=text.strip())
        return node

    return transform(query, worded) if query is not None else None


def _check(search: "Search[Any]", text: str) -> "Search[Any]":
    """The cheapest search that tells whether ``search`` finds ``text``."""
    spec = replace(
        search.spec,
        query=with_text(search.spec.query, text),
        page=1,
        page_size=1,
        after=None,
        after_sort="",
        snapshot=None,
    )
    if not spec.native:
        return replace(
            search,
            spec=replace(
                spec,
                filters=(*spec.filters, *picking.selection_filters(spec)),
                facets=(),
                pick_within=(),
                sort=(),
                boosts=(),
                collapse=None,
                highlight=(),
                snippets=None,
            ),
        )
    # A hook edits the request it was written for, which may be its facets,
    # sort or highlights: they stay. Boosts the engine can't apply never
    # reach the request, and would have sift fetch every match to rank it.
    if search.get_backend().features.support(Feature.RANKING_BOOST) is not (
        Support.NATIVE
    ):
        spec = replace(spec, boosts=())
    search = replace(search, spec=spec)
    plan = picking.plan(search)
    return plan.main if plan is not None else search
