"""py-sift: backend-agnostic search for Python.

Nothing here may import Django (enforced by a ruff rule and a test);
framework integrations such as django-sift build on it.
"""

from sift.backends import (
    BaseBackend,
    Compiler,
    Issue,
    Level,
    WriteResult,
    handles,
)
from sift.backends import (
    backends as search_backends,
)
from sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    Support,
    WriteVisibility,
)
from sift.backends.base.highlight import Snippets
from sift.display.looks import (
    ColourNames,
    Colours,
    Flags,
    Images,
    Labels,
    Look,
    Symbols,
)
from sift.exceptions import (
    ConfigurationError,
    FieldError,
    InvalidBackend,
    InvalidCursor,
    InvalidRule,
    InvalidSearch,
    RegistryError,
    SiftError,
    UnsupportedFeature,
)
from sift.params import InvalidParams, ParamError, SearchParams
from sift.query.facets import (
    Bucket,
    CalendarInterval,
    FacetResult,
    HistogramFacet,
    RangeFacet,
    Stats,
    StatsFacet,
    TermsFacet,
)
from sift.query.lookups import Q, register_lookup
from sift.query.multi import MultiHit, MultiResults, MultiSearch
from sift.query.nodes import (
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
from sift.query.profiles import Matching, Profile, Searched
from sift.query.rewrite import register_rewriter
from sift.query.search import Search, SearchSpec
from sift.query.sorting import Sort, score
from sift.registry import register, registry
from sift.results import Highlights, Hit, Results
from sift.schema.attributes import Attributes
from sift.schema.catalogs import visible_to
from sift.schema.fields import (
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
from sift.schema.index import Document, Index
from sift.schema.objects import NestedField, Object, ObjectField
from sift.schema.partitions import Partitions
from sift.schema.periods import Period
from sift.schema.translations import Translate, Translations
from sift.text.normalizers import Normalizer

__all__ = [
    "Normalizer",
    "Partitions",
    "visible_to",
    "Translate",
    "Translations",
    "ColourNames",
    "Flags",
    "Colours",
    "Images",
    "Symbols",
    "Labels",
    "Look",
    "Matching",
    "Profile",
    "Searched",
    "Autocomplete",
    "DocumentIds",
    "Everything",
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
    "GeoBox",
    "GeoPolygon",
    "GeoPoint",
    "GeoPointField",
    "Highlights",
    "HistogramFacet",
    "RangeFacet",
    "Stats",
    "StatsFacet",
    "Hit",
    "Index",
    "IntegerField",
    "InvalidBackend",
    "InvalidCursor",
    "InvalidRule",
    "InvalidSearch",
    "Issue",
    "KeywordField",
    "Level",
    "Limits",
    "Attributes",
    "ListField",
    "NestedField",
    "Object",
    "ObjectField",
    "Period",
    "Match",
    "MultiHit",
    "MultiResults",
    "MultiSearch",
    "Node",
    "Operator",
    "Phrase",
    "Q",
    "RegistryError",
    "Results",
    "InvalidParams",
    "ParamError",
    "Search",
    "SearchParams",
    "Snippets",
    "params",
    "SearchSpec",
    "SiftError",
    "Sort",
    "Support",
    "TermsFacet",
    "TextField",
    "UserQuery",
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
