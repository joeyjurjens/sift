"""Turning ``nearest_text()`` queries into vectors, where engines don't.

A backend lists the vector fields its engine embeds
(``BaseBackend.engine_embedded``). For every other field, the query text is
embedded here with the field's Python embedder before the search runs.
"""

from collections.abc import Collection
from dataclasses import replace
from typing import TYPE_CHECKING

from sift.query.nodes import Hybrid, NearestText, Node, Pinned

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index


def find_text(node: Node | None) -> NearestText | None:
    """The ``NearestText`` a query is built on, if any."""
    if isinstance(node, Pinned):
        return find_text(node.query)
    if isinstance(node, Hybrid):
        return node.vector if isinstance(node.vector, NearestText) else None
    return node if isinstance(node, NearestText) else None


def needs_embedding(spec: "SearchSpec", engine_embedded: Collection[str]) -> bool:
    found = find_text(spec.query)
    return found is not None and found.field not in engine_embedded


def resolve(
    index: type["Index"], spec: "SearchSpec", engine_embedded: Collection[str]
) -> "SearchSpec":
    """``spec`` with query text embedded, unless the engine embeds it."""
    if not needs_embedding(spec, engine_embedded):
        return spec
    return replace(spec, query=_embedded(index, spec.query))


def _embedded(index: type["Index"], node: Node | None) -> Node | None:
    if isinstance(node, Pinned):
        inner = _embedded(index, node.query)
        assert inner is not None
        return replace(node, query=inner)
    if isinstance(node, Hybrid) and isinstance(node.vector, NearestText):
        vector = _embedded(index, node.vector)
        return replace(node, vector=vector)
    if isinstance(node, NearestText):
        # Imported here, so sift.backends imports before sift.schema.fields does.
        from sift.schema.fields import VectorField

        declared = index.get_field(node.field)
        assert isinstance(declared, VectorField)
        return declared.embed_query(node)
    return node
