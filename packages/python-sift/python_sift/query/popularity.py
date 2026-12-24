"""Lifting popular documents in every text search of an index with a
``PopularityField`` (``python_sift.schema.popularity``).

The search gets the ``boost()`` the field declares, unless it says itself
what popularity should do: with a ``boost()`` or ``order_by()`` on the field.
"""

from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from python_sift.query.nodes import (
    Hybrid,
    Nearest,
    NearestText,
    TextNode,
    ValueMatch,
)
from python_sift.query.ranking import Boost
from python_sift.query.sorting import SCORE
from python_sift.schema.popularity import ranking_fields

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type NotStored = Callable[[type["Index"], str], Collection[str]]

not_stored: NotStored | None = None
"""The fields the documents of an index on a backend (its alias) don't have
until a rebuild, which an engine with a schema refuses to rank by.
Integrations that keep track set it (django-sift does); without it, a field
is taken to be there."""


def ranks_text(spec: "SearchSpec") -> bool:
    """Whether ``spec`` looks for text and lists the best match first. Not
    for vectors: a boost would keep engines from fusing them natively."""
    if spec.query is None or not spec.ranked:
        return False
    if spec.sort and (spec.sort[0].field != SCORE or not spec.sort[0].descending):
        return False
    nodes = tuple(spec.query.walk())
    return any(isinstance(node, TextNode | ValueMatch) for node in nodes) and not any(
        isinstance(node, Hybrid | Nearest | NearestText) for node in nodes
    )


def lift(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    """``spec`` with the boosts of ``index``'s popularity fields, as far as
    ``backend`` takes them. Meilisearch, which can't boost by a value, ranks
    by the field through its index settings instead."""
    fields = ranking_fields(index)
    if not fields or not ranks_text(spec):
        return spec
    taken = {boost.field for boost in spec.boosts if isinstance(boost, Boost)}
    taken.update(sort.field for sort in spec.sort)
    if not_stored is not None:
        taken.update(not_stored(index, backend.alias))
    for field in fields:
        if field.name in taken:
            continue
        boost = Boost(field.name, field.boost)
        lifted = spec.lifted(boost)
        if backend.can_boost(index, lifted):
            spec = lifted
    return spec


def lifts(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend", name: str
) -> bool:
    """Whether the popularity field ``name`` counts in the ranking of
    ``spec``, a search as it ran."""
    if spec.sort and spec.sort[0].field != SCORE:
        return False
    if any(isinstance(b, Boost) and b.field == name for b in spec.boosts):
        return True
    if backend.family != "meilisearch":
        return False
    # A project's own ranking rules replace sift's.
    rules = getattr(backend, "index_settings", {}).get("rankingRules")
    return (
        (rules is None or any(name in rule for rule in rules))
        and ranks_text(spec)
        and name in {field.name for field in ranking_fields(index)}
        and name not in {sort.field for sort in spec.sort}
    )
