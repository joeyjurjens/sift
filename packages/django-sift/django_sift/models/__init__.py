"""django-sift's models, one module per concern, all importable from
``django_sift.models``. The recorded searches are
``django_sift.contrib.analytics``'s."""

from django_sift.models.analysis import Analyzer, AnalyzerStep
from django_sift.models.fields import FieldConfig
from django_sift.models.forms import FormPicking, FormRule, FormSetting
from django_sift.models.indexing import (
    AppliedSchema,
    IndexJob,
    PendingChange,
    SearchIndex,
)
from django_sift.models.looks import ValueLook, ValueLookSource
from django_sift.models.profiles import ProfileField, SearchProfile
from django_sift.models.rewrites import (
    Curation,
    RankingRule,
    StopwordList,
    SynonymRule,
)
from django_sift.models.suggestions import (
    SearchSuggestions,
    SuggestedSearch,
    SuggestionLine,
)
from django_sift.models.typos import TypoRules

__all__ = [
    "Analyzer",
    "AnalyzerStep",
    "AppliedSchema",
    "Curation",
    "FieldConfig",
    "FormPicking",
    "FormRule",
    "FormSetting",
    "IndexJob",
    "PendingChange",
    "ProfileField",
    "RankingRule",
    "SearchIndex",
    "SearchProfile",
    "SearchSuggestions",
    "StopwordList",
    "SuggestedSearch",
    "SuggestionLine",
    "SynonymRule",
    "TypoRules",
    "ValueLook",
    "ValueLookSource",
]
