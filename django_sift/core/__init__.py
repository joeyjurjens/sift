"""The framework-agnostic core.

Nothing under this package may import Django (enforced by a ruff rule and
a test), so it can later be extracted into its own distribution.
"""

from .backends import (
    BaseBackend,
    Compiler,
    Issue,
    Level,
    WriteResult,
    handles,
)
from .backends import (
    backends as search_backends,
)
from .exceptions import (
    ConfigurationError,
    FieldError,
    InvalidBackend,
    RegistryError,
    SiftError,
    UnsupportedFeature,
)
from .facets import Bucket, CalendarInterval, FacetResult, HistogramFacet, TermsFacet
from .features import Feature, Features, Limits, Support, WriteVisibility
from .fields import (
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
)
from .index import Document, Index
from .query import (
    Autocomplete,
    Comparison,
    FieldBoost,
    Fuzzy,
    Match,
    Node,
    Operator,
    Phrase,
    Q,
    register_lookup,
)
from .registry import register, registry
from .results import Highlights, Hit, Results
from .search import Search, SearchSpec
from .sorting import Sort, score

__all__ = [
    "Autocomplete",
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
    "UnsupportedFeature",
    "WriteResult",
    "WriteVisibility",
    "handles",
    "register",
    "register_lookup",
    "registry",
    "score",
    "search_backends",
]
