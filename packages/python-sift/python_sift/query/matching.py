"""Which elements of a nested field matched: the red M variant of a shirt,
the room that sleeps four.

A search filtering with ``ProductIndex.variants.match(...)`` finds
documents with such an element; ``hit.matched["variants"]`` says which
ones, as the same typed objects ``hit.doc.variants`` holds, in their
order::

    variants = ProductIndex.variants
    results = (
        ProductIndex.search("shirt")
        .filter(variants.match((variants.color == "red") & (variants.size == "M")))
        .execute()
    )
    for hit in results:
        variant = hit.matched["variants"][0]  # show its image, price, SKU

The elements are in each hit's document already, so sift checks the
``match()`` conditions on them itself, alike on every engine, without the
engine's own "inner hits". Only conditions every hit meets count: a
``match()`` at the top of the filters or inside an and, not one under an
or or a not (a hit may be there for another reason). Several ``match()``
on one field: an element meeting any of them. A field ``only()`` left out
has no elements to tell.
"""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.query.evaluate import Predicate, element_test
from python_sift.query.nodes import Within, required

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results


def annotate(spec: "SearchSpec", results: "Results[Any]") -> "Results[Any]":
    """``results`` with each hit's matched elements (``Hit.matched``)."""
    matches = [node for node in required(spec.filters) if isinstance(node, Within)]
    if not matches or not results.hits:
        return results
    from python_sift.backends.base.handler import backends

    identity = backends[results.alias].bucket_identity
    tests: dict[str, list[Predicate]] = {}
    for node in matches:
        tests.setdefault(node.path, []).append(
            element_test(node.path, node.child, identity)
        )
    hits = []
    for hit in results.hits:
        matched: dict[str, list[Any]] = {}
        positions: dict[str, tuple[int, ...]] = {}
        for path, predicates in tests.items():
            elements = hit.doc._data.get(path)
            if not isinstance(elements, list):
                continue
            found = tuple(
                position
                for position, element in enumerate(elements)
                if any(test(element) for test in predicates)
            )
            objects = getattr(hit.doc, path, None) or []
            matched[path] = [objects[position] for position in found]
            positions[path] = found
        hits.append(replace(hit, matched=matched, matched_positions=positions))
    return replace(results, hits=tuple(hits))
