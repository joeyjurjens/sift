"""Behaviour every backend must share, as a reusable pytest suite.

Backends (including third-party ones) subclass ``BackendConformance`` in a
test module and override the ``alias`` fixture to name a configured backend:

    class TestMyBackend(BackendConformance):
        @pytest.fixture
        def alias(self) -> str:
            return "my-backend"

Tests for optional features skip when the backend doesn't declare them, and
``test_undeclared_features_raise`` checks that it then refuses them loudly.
Assertions stick to what users can rely on everywhere: membership, order and
counts, never exact relevance scores. Each concern is a mixin of its own
(``sift.testing.text``, ``sift.testing.facets``, …), so a backend can also
run only some. Requires pytest.
"""

from sift.testing.configured import ConfiguredConformance
from sift.testing.documents import (
    DUTCH,
    PLACES,
    PRODUCTS,
    STORIES,
    TITLED,
    TRANSLATED,
    TRICKY,
    TYPED,
    ConformanceAuthor,
    ConformanceDutchIndex,
    ConformancePartitionedIndex,
    ConformancePlaceIndex,
    ConformancePricedIndex,
    ConformanceProductIndex,
    ConformanceStoryIndex,
    ConformanceTitledIndex,
    ConformanceTranslatedIndex,
    ConformanceTrickyIndex,
    ConformanceTypingIndex,
    ConformanceVariant,
)
from sift.testing.facets import FacetConformance
from sift.testing.filters import FilterConformance
from sift.testing.geo import GeoConformance
from sift.testing.indexing import IndexingConformance
from sift.testing.languages import LanguageConformance
from sift.testing.nested import NestedConformance
from sift.testing.ranking import RankingConformance
from sift.testing.searching import SearchingConformance
from sift.testing.sorting_paging import SortingPagingConformance
from sift.testing.text import TextConformance
from sift.testing.tricky import TrickyConformance
from sift.testing.vectors import VectorConformance

__all__ = [
    "DUTCH",
    "PLACES",
    "PRODUCTS",
    "STORIES",
    "TITLED",
    "TRANSLATED",
    "TRICKY",
    "TYPED",
    "BackendConformance",
    "ConfiguredConformance",
    "ConformanceAuthor",
    "ConformanceDutchIndex",
    "ConformancePartitionedIndex",
    "ConformancePlaceIndex",
    "ConformancePricedIndex",
    "ConformanceProductIndex",
    "ConformanceStoryIndex",
    "ConformanceTitledIndex",
    "ConformanceTranslatedIndex",
    "ConformanceTrickyIndex",
    "ConformanceTypingIndex",
    "ConformanceVariant",
    "FacetConformance",
    "FilterConformance",
    "GeoConformance",
    "IndexingConformance",
    "LanguageConformance",
    "NestedConformance",
    "RankingConformance",
    "SearchingConformance",
    "SortingPagingConformance",
    "TextConformance",
    "TrickyConformance",
    "VectorConformance",
]


class BackendConformance(
    SearchingConformance,
    TextConformance,
    FilterConformance,
    GeoConformance,
    FacetConformance,
    RankingConformance,
    SortingPagingConformance,
    NestedConformance,
    VectorConformance,
    ConfiguredConformance,
    LanguageConformance,
    IndexingConformance,
    TrickyConformance,
):
    """Every concern's tests, run against the backend named by ``alias``."""
