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
(``python_sift.testing.text``, ``python_sift.testing.facets``, …), so a backend can also
run only some. Requires pytest.

For testing how well a project's own searches rank, instead of a backend, see
``python_sift.relevance``.
"""

from python_sift.relevance import (
    RelevanceCase,
    RelevanceChange,
    RelevanceComparison,
    RelevanceOutcome,
    RelevanceReport,
    aassert_relevant,
    acompare_relevance,
    aevaluate_relevance,
    assert_relevant,
    compare_relevance,
    evaluate_relevance,
    load_relevance_cases,
)
from python_sift.testing.configured import ConfiguredConformance
from python_sift.testing.documents import (
    CODED,
    DUTCH,
    EVENTS,
    PLACES,
    PRODUCTS,
    ROUTES,
    STORIES,
    TITLED,
    TRANSLATED,
    TRICKY,
    TYPED,
    ConformanceAuthor,
    ConformanceCodedIndex,
    ConformanceDutchIndex,
    ConformanceEventIndex,
    ConformancePartitionedIndex,
    ConformancePlaceIndex,
    ConformancePricedIndex,
    ConformanceProductIndex,
    ConformanceRouteIndex,
    ConformanceStoryIndex,
    ConformanceTitledIndex,
    ConformanceTranslatedIndex,
    ConformanceTrickyIndex,
    ConformanceTypingIndex,
    ConformanceVariant,
)
from python_sift.testing.facets import FacetConformance
from python_sift.testing.filters import FilterConformance
from python_sift.testing.geo import GeoConformance
from python_sift.testing.indexing import IndexingConformance
from python_sift.testing.keywords import KeywordConformance
from python_sift.testing.languages import LanguageConformance
from python_sift.testing.nested import NestedConformance
from python_sift.testing.ranking import RankingConformance
from python_sift.testing.searching import SearchingConformance
from python_sift.testing.sorting_paging import SortingPagingConformance
from python_sift.testing.text import TextConformance
from python_sift.testing.tricky import TrickyConformance
from python_sift.testing.vectors import VectorConformance

__all__ = [
    "CODED",
    "DUTCH",
    "EVENTS",
    "PLACES",
    "PRODUCTS",
    "ROUTES",
    "STORIES",
    "TITLED",
    "TRANSLATED",
    "TRICKY",
    "TYPED",
    "BackendConformance",
    "ConfiguredConformance",
    "ConformanceAuthor",
    "ConformanceCodedIndex",
    "ConformanceDutchIndex",
    "ConformanceEventIndex",
    "ConformancePartitionedIndex",
    "ConformancePlaceIndex",
    "ConformancePricedIndex",
    "ConformanceProductIndex",
    "ConformanceRouteIndex",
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
    "KeywordConformance",
    "LanguageConformance",
    "NestedConformance",
    "RankingConformance",
    "RelevanceCase",
    "RelevanceChange",
    "RelevanceComparison",
    "RelevanceOutcome",
    "RelevanceReport",
    "SearchingConformance",
    "SortingPagingConformance",
    "TextConformance",
    "TrickyConformance",
    "VectorConformance",
    "aassert_relevant",
    "acompare_relevance",
    "aevaluate_relevance",
    "assert_relevant",
    "compare_relevance",
    "evaluate_relevance",
    "load_relevance_cases",
]


class BackendConformance(
    SearchingConformance,
    TextConformance,
    KeywordConformance,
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
