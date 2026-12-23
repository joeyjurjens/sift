"""Hierarchical facets backed by ordinary keyword lists.

Store every ancestor once per document. Summing child counts would count a
document filed under two siblings twice, and miss one filed at the parent.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from python_sift.exceptions import DocumentError, InvalidSearch, UnsupportedFeature
from python_sift.query.facets import TermsFacet
from python_sift.schema.fields import KeywordField, ListField

if TYPE_CHECKING:
    from python_sift.results import Bucket, Results


@dataclass(frozen=True)
class Branch:
    path: str
    label: str
    count: int
    selected: bool
    children: tuple["Branch", ...]


def _parts(path: str) -> list[str]:
    if not isinstance(path, str):
        raise ValueError("A category path must be text.")
    parts = [part.strip() for part in path.split("/")]
    if not all(parts) or len(parts) > 64:
        raise ValueError("Give 1 to 64 non-empty path segments separated by '/'.")
    return parts


class HierarchyField(ListField[str]):
    """One or more slash-separated paths, stored with their ancestors."""

    def __init__(
        self,
        *,
        source: str = "",
        per: str | Literal[False] | None = None,
        label: str = "",
        description: str = "",
        options: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            KeywordField(),
            filterable=True,
            facetable=True,
            source=source,
            per=per,
            label=label,
            description=description,
            options=options or {},
        )

    def normalize(self, value: Any) -> list[str]:
        if value is None:
            return []
        found: dict[str, None] = {}
        try:
            for path in [value] if isinstance(value, str) else value:
                parts = _parts(path)
                for end in range(1, len(parts) + 1):
                    found["/".join(parts[:end])] = None
        except (ValueError, TypeError) as error:
            raise DocumentError(f"Invalid path for {self.name}: {error}") from error
        return list(found)

    def parse(self, text: str) -> str:
        return "/".join(_parts(text))

    def hierarchy(self, *selected: str, size: int = 1000) -> TermsFacet:
        """Select branches while keeping the counts of their siblings."""
        if size < 1:
            raise ValueError("A hierarchy needs room for at least one path.")
        return self.terms(size=size + 1, multi=True).select(
            *(self.parse(p) for p in selected)
        )

    def tree(self, results: "Results[Any]") -> tuple[Branch, ...]:
        """Build a complete tree, most frequent siblings first."""
        from python_sift.backends.base.handler import backends

        counted = results.facets.get(self.name)
        facet = next(
            (f for f in results.spec.facets if counted and f.field == counted.field),
            None,
        )
        if counted is None or not isinstance(facet, TermsFacet):
            raise InvalidSearch(f"Request a hierarchy facet on {self.name!r} first.")
        buckets = counted.buckets
        limit = backends[results.alias].max_values_per_facet if results.alias else None
        if len(buckets) >= min(facet.size, limit or facet.size):
            raise UnsupportedFeature(
                f"building a complete hierarchy from capped counts for {self.name!r}",
                backend=results.alias,
                hint="Increase the hierarchy size and the engine's facet limit, or narrow the search.",
            )
        children: dict[str, list[Bucket]] = defaultdict(list)
        paths = {bucket.value for bucket in buckets}
        for bucket in buckets:
            parent = bucket.value.rpartition("/")[0]
            if parent and parent not in paths:
                if bucket.count:
                    raise InvalidSearch(
                        f"Missing ancestor {parent!r}. Rebuild the index."
                    )
                # Retain a selected path with zero matches so it can be unticked.
                parent = ""
            children[parent].append(bucket)

        def below(parent: str) -> tuple[Branch, ...]:
            return tuple(
                Branch(
                    item.value,
                    item.value.removeprefix(parent + "/") if parent else item.value,
                    item.count,
                    item.selected,
                    below(item.value),
                )
                for item in sorted(
                    children.get(parent, ()), key=lambda b: (-b.count, b.value)
                )
            )

        return below("")
