"""What the hosted engines (Meilisearch, Typesense) share: how values are
stored (numbers), the facets they emulate alike (facets) and their
one-string text queries (text)."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec


def apply_hooks(spec: "SearchSpec", query: dict[str, Any]) -> dict[str, Any]:
    for hook in spec.native:
        changed = hook(query)
        if changed is not None:
            query = changed
    return query
