"""The framework-agnostic core.

Nothing under this package may import Django (enforced by a ruff rule and
a test), so it can later be extracted into its own distribution.
"""

from django_sift.core.backends import (
    BaseBackend,
    Compiler,
    Issue,
    Level,
    WriteResult,
    handles,
)
from django_sift.core.backends import (
    backends as search_backends,
)
from django_sift.core.backends.features import (
    Feature,
    Features,
    Limits,
    Support,
    WriteVisibility,
)
from django_sift.core.exceptions import (
    ConfigurationError,
    FieldError,
    InvalidBackend,
    RegistryError,
    SiftError,
    UnsupportedFeature,
)
from django_sift.core.fields import (
    BooleanField,
    DateField,
    DateTimeField,
    DecimalField,
    Field,
    FloatField,
    GeoPoint,
    GeoPointField,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
    VectorField,
)
from django_sift.core.index import Document, Index
from django_sift.core.query.facets import (
    Bucket,
    CalendarInterval,
    FacetResult,
    HistogramFacet,
    TermsFacet,
)
from django_sift.core.query.lookups import Q, register_lookup
from django_sift.core.query.nodes import (
    Autocomplete,
    Comparison,
    DocumentIds,
    FieldBoost,
    Fuzzy,
    Hybrid,
    Match,
    Nearest,
    Node,
    Operator,
    Phrase,
    Pinned,
    Similarity,
)
from django_sift.core.query.rewrite import register_rewriter
from django_sift.core.query.search import Search, SearchSpec
from django_sift.core.query.sorting import Sort, score
from django_sift.core.registry import register, registry
from django_sift.core.results import Highlights, Hit, Results

__all__ = [
    "Autocomplete",
    "DocumentIds",
    "Hybrid",
    "Nearest",
    "Pinned",
    "Similarity",
    "BaseBackend",
    "BooleanField",
    "Bucket",
    "CalendarInterval",
    "Comparison",
    "Compiler",
    "ConfigurationError",
    "DateField",
    "DateTimeField",
    "DecimalField",
    "Document",
    "FacetResult",
    "Feature",
    "Features",
    "Field",
    "FieldBoost",
    "FieldError",
    "FloatField",
    "Fuzzy",
    "GeoPoint",
    "GeoPointField",
    "Highlights",
    "HistogramFacet",
    "Hit",
    "Index",
    "IntegerField",
    "InvalidBackend",
    "Issue",
    "KeywordField",
    "Level",
    "Limits",
    "ListField",
    "Match",
    "Node",
    "Operator",
    "Phrase",
    "Q",
    "RegistryError",
    "Results",
    "Search",
    "SearchSpec",
    "SiftError",
    "Sort",
    "Support",
    "TermsFacet",
    "TextField",
    "VectorField",
    "UnsupportedFeature",
    "WriteResult",
    "WriteVisibility",
    "handles",
    "register",
    "register_lookup",
    "register_rewriter",
    "registry",
    "score",
    "search_backends",
]
