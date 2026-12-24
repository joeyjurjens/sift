"""python-sift: backend-agnostic search for Python.

Nothing here may import Django (enforced by a ruff rule and a test);
framework integrations such as django-sift build on it.
"""

from python_sift.backends import (
    BaseBackend,
    Compiler,
    Issue,
    Level,
    WriteResult,
    handles,
)
from python_sift.backends import (
    backends as search_backends,
)
from python_sift.backends.base.cache import CacheStore, ResultCache
from python_sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    Support,
    WriteVisibility,
)
from python_sift.display.highlight import Snippets
from python_sift.display.looks import (
    ColourNames,
    Colours,
    Flags,
    Images,
    Labels,
    Look,
    Symbols,
)
from python_sift.exceptions import (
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
from python_sift.params import SearchParams
from python_sift.query.catalogs import visible_to
from python_sift.query.facets import (
    CalendarInterval,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.lookups import Q, register_lookup
from python_sift.query.multi import MultiHit, MultiResults, MultiSearch
from python_sift.query.nodes import (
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
from python_sift.query.profiles import Matching, Profile, Searched, Words
from python_sift.query.rewrite import register_rewriter
from python_sift.query.search import Search, SearchSpec
from python_sift.query.sorting import Sort, score
from python_sift.query.typos import Typos
from python_sift.registry import register, registry
from python_sift.results import Bucket, FacetResult, Highlights, Hit, Results, Stats
from python_sift.schema.attributes import Attributes
from python_sift.schema.fields import (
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
from python_sift.schema.hierarchy import HierarchyField
from python_sift.schema.index import Document, Index
from python_sift.schema.objects import NestedField, Object, ObjectField
from python_sift.schema.partitions import Partitions
from python_sift.schema.periods import Period
from python_sift.schema.phonetics import PhoneticField
from python_sift.schema.popularity import PopularityField
from python_sift.schema.translations import Translate, Translations
from python_sift.text.normalizers import Normalizer, Remove

# isort: split
# The params module, as sift.params; after the rest, whose order matters to
# query and backends importing each other.
from python_sift import params

__all__ = [
    "Attributes",
    "Autocomplete",
    "BackendError",
    "BaseBackend",
    "BooleanField",
    "Bucket",
    "CacheStore",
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
    "HierarchyField",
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
    "PhoneticField",
    "Phrase",
    "Pinned",
    "PopularityField",
    "Profile",
    "Q",
    "RangeFacet",
    "RebuildRunning",
    "RegistryError",
    "Remove",
    "ResultCache",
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
    "Typos",
    "UnsupportedFeature",
    "UserQuery",
    "VectorField",
    "Words",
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
