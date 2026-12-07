"""Turning ``nearest_text()`` queries into vectors, where engines don't.

A backend lists the vector fields its engine embeds
(``BaseBackend.engine_embedded``). For every other field, the query text is
embedded here with the field's Python embedder before the search runs.
"""

from collections.abc import Collection
from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.query.nodes import Hybrid, NearestText, Node, Pinned, transform

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def find_text(node: Node | None) -> NearestText | None:
    """The ``NearestText`` a query is built on, if any."""
    if isinstance(node, Pinned):
        return find_text(node.query)
    if isinstance(node, Hybrid):
        return node.vector if isinstance(node.vector, NearestText) else None
    return node if isinstance(node, NearestText) else None


def needs_embedding(spec: "SearchSpec", engine_embedded: Collection[str]) -> bool:
    return spec.query is not None and any(
        isinstance(node, NearestText) and node.field not in engine_embedded
        for node in spec.query.walk()
    )


def resolve(
    index: type["Index"], spec: "SearchSpec", engine_embedded: Collection[str]
) -> "SearchSpec":
    """``spec`` with query text embedded, unless the engine embeds it."""
    if spec.query is None or not needs_embedding(spec, engine_embedded):
        return spec

    def embedded(node: Node) -> Node:
        if not isinstance(node, NearestText) or node.field in engine_embedded:
            return node
        # Imported here, so sift.backends imports before sift.schema.fields does.
        from python_sift.schema.fields import VectorField

        declared = index.get_field(node.field)
        assert isinstance(declared, VectorField)
        return declared.embed_query(node)

    return replace(spec, query=transform(spec.query, embedded))
