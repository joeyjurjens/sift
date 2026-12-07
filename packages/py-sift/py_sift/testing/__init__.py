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
(``py_sift.testing.text``, ``py_sift.testing.facets``, …), so a backend can also
run only some. Requires pytest.
"""

from py_sift.testing.configured import ConfiguredConformance
from py_sift.testing.documents import (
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
from py_sift.testing.facets import FacetConformance
from py_sift.testing.filters import FilterConformance
from py_sift.testing.geo import GeoConformance
from py_sift.testing.indexing import IndexingConformance
from py_sift.testing.languages import LanguageConformance
from py_sift.testing.nested import NestedConformance
from py_sift.testing.ranking import RankingConformance
from py_sift.testing.searching import SearchingConformance
from py_sift.testing.sorting_paging import SortingPagingConformance
from py_sift.testing.text import TextConformance
from py_sift.testing.tricky import TrickyConformance
from py_sift.testing.vectors import VectorConformance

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
