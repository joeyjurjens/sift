from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .facets import FacetResult
from .fields import Field

if TYPE_CHECKING:
    from .index import Index
    from .search import SearchSpec

type Highlights = Mapping[str, tuple[str, ...]]
"""Marked-up fragments per field name."""


@dataclass(frozen=True)
class Hit[I: "Index"]:
    id: str
    doc: I
    score: float | None = None
    highlights: Highlights = field(default_factory=dict)


class FacetResults(Mapping[str, FacetResult]):
    """Facet results keyed by field name; field references work as keys too."""

    def __init__(self, results: Mapping[str, FacetResult]) -> None:
        self._results = dict(results)

    def __getitem__(self, key: str | Field[Any]) -> FacetResult:
        return self._results[key if isinstance(key, str) else key.name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._results)

    def __len__(self) -> int:
        return len(self._results)


@dataclass(frozen=True)
class Results[I: "Index"]:
    """A normalized response; ``raw`` keeps the untouched native response."""

    index: type[I]
    spec: "SearchSpec"
    hits: tuple[Hit[I], ...]
    total: int
    total_is_exact: bool = True
    facets: FacetResults = field(default_factory=lambda: FacetResults({}))
    raw: Any = None

    def __iter__(self) -> Iterator[Hit[I]]:
        return iter(self.hits)

    def __len__(self) -> int:
        return len(self.hits)

    def objects(self) -> list[Any]:
        return self.index.load_objects([hit.id for hit in self.hits])
