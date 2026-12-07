"""py-sift: backend-agnostic search for Python.

Nothing here may import Django (enforced by a ruff rule and a test);
framework integrations such as django-sift build on it.
"""

from py_sift.backends import (
    BaseBackend,
    Compiler,
    Issue,
    Level,
    WriteResult,
    handles,
)
from py_sift.backends import (
    backends as search_backends,
)
from py_sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    Support,
    WriteVisibility,
)
from py_sift.display.highlight import Snippets
from py_sift.display.looks import (
    ColourNames,
    Colours,
    Flags,
    Images,
    Labels,
    Look,
    Symbols,
)
from py_sift.exceptions import (
    BackendError,
    ConfigurationError,
    DocumentError,
    FieldError,
    InvalidBackend,
    InvalidCursor,
    InvalidParams,
    InvalidRule,
    InvalidSearch,
    ParamError,
    RebuildRunning,
    RegistryError,
    SiftError,
    UnsupportedFeature,
)
from py_sift.params import SearchParams
from py_sift.query.catalogs import visible_to
from py_sift.query.facets import (
    CalendarInterval,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from py_sift.query.lookups import Q, register_lookup
from py_sift.query.multi import MultiHit, MultiResults, MultiSearch
from py_sift.query.nodes import (
    Autocomplete,
    Comparison,
    DocumentIds,
    Everything,
    FieldBoost,
    Fuzzy,
    GeoBox,
    GeoPolygon,
    Hybrid,
    Match,
    Nearest,
    Node,
    Operator,
    Phrase,
    Pinned,
    Similarity,
    UserQuery,
)
from py_sift.query.profiles import Matching, Profile, Searched
from py_sift.query.rewrite import register_rewriter
from py_sift.query.search import Search, SearchSpec
from py_sift.query.sorting import Sort, score
from py_sift.registry import register, registry
from py_sift.results import Bucket, FacetResult, Highlights, Hit, Results, Stats
from py_sift.schema.attributes import Attributes
from py_sift.schema.fields import (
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
from py_sift.schema.index import Document, Index
from py_sift.schema.objects import NestedField, Object, ObjectField
from py_sift.schema.partitions import Partitions
from py_sift.schema.periods import Period
from py_sift.schema.translations import Translate, Translations
from py_sift.text.normalizers import Normalizer

# isort: split
# The params module, as sift.params; after the rest, whose order matters to
# query and backends importing each other.
from py_sift import params

__all__ = [
    "Attributes",
    "Autocomplete",
    "BackendError",
    "BaseBackend",
    "BooleanField",
    "Bucket",
    "CalendarInterval",
    "ColourNames",
    "Colours",
    "Comparison",
    "Compiler",
    "ConfigurationError",
    "DateField",
    "DateTimeField",
    "DecimalField",
    "Document",
    "DocumentError",
    "DocumentIds",
    "Everything",
    "FacetResult",
    "Feature",
    "Features",
    "Field",
    "FieldBoost",
    "FieldError",
    "Flags",
    "FloatField",
    "Fuzzy",
    "GeoBox",
    "GeoPoint",
    "GeoPointField",
    "GeoPolygon",
    "Highlights",
    "HistogramFacet",
    "Hit",
    "Hybrid",
    "Images",
    "Index",
    "IntegerField",
    "InvalidBackend",
    "InvalidCursor",
    "InvalidParams",
    "InvalidRule",
    "InvalidSearch",
    "Issue",
    "KeywordField",
    "Labels",
    "Level",
    "Limits",
    "ListField",
    "Look",
    "Match",
    "Matching",
    "MultiHit",
    "MultiResults",
    "MultiSearch",
    "Nearest",
    "NestedField",
    "Node",
    "Normalizer",
    "Object",
    "ObjectField",
    "Operator",
    "ParamError",
    "Partitions",
    "Period",
    "Phrase",
    "Pinned",
    "Profile",
    "Q",
    "RangeFacet",
    "RebuildRunning",
    "RegistryError",
    "Results",
    "Search",
    "SearchParams",
    "SearchSpec",
    "Searched",
    "SiftError",
    "Similarity",
    "Snippets",
    "Sort",
    "Stats",
    "StatsFacet",
    "Support",
    "Symbols",
    "TermsFacet",
    "TextField",
    "Translate",
    "Translations",
    "UnsupportedFeature",
    "UserQuery",
    "VectorField",
    "WriteResult",
    "WriteVisibility",
    "handles",
    "params",
    "register",
    "register_lookup",
    "register_rewriter",
    "registry",
    "score",
    "search_backends",
    "visible_to",
]
