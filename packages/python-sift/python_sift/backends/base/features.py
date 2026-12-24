from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any


class Feature(StrEnum):
    """Capabilities a backend may offer.

    Named ``<GROUP>_<NAME>`` with the value ``"group.name"``, so they group
    naturally ("text.*", "facet.*") when exposed as data to the admin or to
    other tools (``Features.as_dict()``).
    """

    TEXT_MATCH = "text.match"
    TEXT_SPLIT_JOIN = "text.split_join"
    TEXT_PHRASE = "text.phrase"
    TEXT_FUZZY = "text.fuzzy"
    TEXT_TYPO_RULES = "text.typo_rules"
    """An index's typo rules (``python_sift.query.typos``): letters before
    one or two typos, and typos in words with digits."""
    TEXT_TYPO_PER_SEARCH = "text.typo_per_search"
    """Typo rules given to one search (``Fuzzy(typos=...)``)."""
    TEXT_TYPO_EXACT_WORDS = "text.typo_exact_words"
    """Words never read as a typo of another (``Typos(exact=...)``)."""
    TEXT_AUTOCOMPLETE = "text.autocomplete"
    TEXT_LANGUAGE = "text.language"
    """Text fields analysed in their own ``language``: split into words and
    normalised the way that language needs."""
    TEXT_STEMMING = "text.stemming"
    """Words in a field's ``language`` also match their other forms
    ("katten" finds "kat"); engines with ``TEXT_LANGUAGE`` but not this
    match words as written."""
    TEXT_ANALYZERS = "text.analyzers"
    """Custom analyzers (``python_sift.text.analysis``) on text fields, and previews of them."""
    TEXT_ANALYZE = "text.analyze"
    """``backend.analyze()``: the tokens the engine makes of some text."""
    TEXT_STOPWORDS = "text.stopwords"
    """The engine leaves stopwords out itself (``set_stopwords``); without
    it, sift removes them from queries instead."""
    TEXT_SYNONYMS = "text.synonyms"
    """The engine applies synonym rules itself (``set_synonyms``); without
    it, sift expands queries instead."""
    TEXT_USER_SYNTAX = "text.user_syntax"
    """The engine reads ``UserQuery`` syntax itself; otherwise sift parses it."""
    TEXT_MORE_LIKE_THIS = "text.more_like_this"
    """A native "more like this" query; others emulate ``similar_to()``."""
    TEXT_KEYWORD_VALUES = "text.keyword_values"
    """Keyword fields a text search reads match its whole text, or with
    ``Matching.PREFIX`` the start of their value (``ValueMatch``), after
    the field's normalizer. Without it the engine reads them as words."""
    TEXT_MINIMUM_MATCH = "text.minimum_match"
    """``Match(at_least=...)``: results need that many of the words."""
    TEXT_RELAX = "text.relax"
    """``Match(relax=True)``: words are dropped from the end when nothing
    has them all. Native on engines that do it themselves; sift searches
    again with fewer words everywhere else."""
    TEXT_SUGGEST = "text.suggest"
    """Spelling suggestions: ``Search.suggest()``."""
    FILTER_STARTSWITH = "filter.startswith"
    FILTER_NESTED = "filter.nested"
    """Conditions matched within one element of a nested field (``match()``)."""
    FILTER_GEO = "filter.geo"
    FILTER_GEO_POLYGON = "filter.geo_polygon"
    """Points inside a polygon (``within_polygon()``)."""
    SORT_GEO_DISTANCE = "sort.geo_distance"
    RANKING_BOOST = "ranking.boost"
    """A number, date or distance lifts a hit (``boost()``,
    ``boost_distance()``)."""
    RANKING_BOOST_IF = "ranking.boost_if"
    """A condition lifts or lowers a hit (``boost_if()``, ``boost_exact()``)."""
    RANKING_BOOST_SCORE = "ranking.boost_score"
    """Boosts multiply the relevance score, so a strong one outweighs a better
    match. Without it (Typesense) they order the hits that match equally
    well, those by condition before those by value."""
    RANKING_PINNED = "ranking.pinned"
    """Documents pinned on top of the results (curation)."""
    FACET_TERMS = "facet.terms"
    FACET_DISJUNCTIVE = "facet.disjunctive"
    FACET_HISTOGRAM = "facet.histogram"
    FACET_RANGES = "facet.ranges"
    FACET_STATS = "facet.stats"
    FACET_SEARCH = "facet.search"
    """Searching within a facet's values (``facet_values()``)."""
    RESULTS_HIGHLIGHT = "results.highlight"
    RESULTS_COLLAPSE = "results.collapse"
    """One hit per value of a field (``Search.collapse()``)."""
    PAGINATION_CURSOR = "pagination.cursor"
    PAGINATION_CURSOR_BY_RELEVANCE = "pagination.cursor_by_relevance"
    """Cursors also work for searches ordered by relevance (score)."""
    PAGINATION_SNAPSHOT = "pagination.snapshot"
    """Paging over a point-in-time view of the index (``snapshot()``)."""
    REQUEST_HOOKS = "request.hooks"
    """``Search.native()`` hooks: code that adjusts the engine's compiled
    request. Backends without one (memory) refuse them rather than search
    without the hook."""
    INDEXING_ATOMIC_REBUILD = "indexing.atomic_rebuild"
    INDEXING_NATIVE_VARIANTS = "indexing.native_variants"
    """The engine fills text variants (``Field(variant_of=...)``) from their
    field's value itself, so documents carry it once; see
    ``python_sift.backends.base.variants``. Without it, sift fills them when indexing."""
    VECTOR_NEAREST = "vector.nearest"
    VECTOR_HYBRID = "vector.hybrid"
    """Text and vector relevance mixed. Native on engines with hybrid search
    of their own, which still leave some searches to sift (see each
    backend's ``native_hybrid``); sift fuses the two searches on backends
    that can run both but not together."""


class Support(StrEnum):
    """How a backend provides a feature.

    Emulated features are implemented by sift on top of the engine (e.g.
    synonyms by query expansion), so they work but may cost more.
    """

    NATIVE = "native"
    EMULATED = "emulated"


class WriteVisibility(StrEnum):
    """When a successful write becomes visible to searches."""

    IMMEDIATE = "immediate"
    REFRESH = "refresh"
    TASK = "task"


@dataclass(frozen=True)
class Limits:
    """Sizes a backend refuses to go beyond; ``None`` is no limit.

    Searches past a limit fail with ``UnsupportedFeature`` before they're
    sent, instead of with an engine error.
    """

    max_total_hits: int | None = None
    """How deep paging can go: page x page size may not exceed it."""
    max_page_size: int | None = None
    """The most hits one page may ask for."""
    max_boost_conditions: int | None = None
    """How many different conditions one search can boost by."""
    max_boost_values: int | None = None
    """How many numbers, dates and distances one search can boost by."""

    def page_size(self, wanted: int) -> int:
        """``wanted``, or the largest page if that's smaller: for code that
        asks for "the first n hits" in one request (Typesense: 250)."""
        if self.max_page_size is None:
            return wanted
        return min(wanted, self.max_page_size)


_BY_SIFT_WITH_TEXT = frozenset(
    {
        Feature.TEXT_SYNONYMS,
        Feature.TEXT_SPLIT_JOIN,
        Feature.TEXT_STOPWORDS,
        Feature.TEXT_USER_SYNTAX,
        Feature.TEXT_MORE_LIKE_THIS,
    }
)
"""What the core does on any backend that matches words, where the engine
doesn't: synonyms and stopwords rewrite the query, search syntax is parsed
by sift, and similar documents are found from their own words."""


@dataclass(frozen=True)
class Features:
    supported: frozenset[Feature] = frozenset()
    emulated: frozenset[Feature] = field(default_factory=frozenset)
    write_visibility: WriteVisibility = WriteVisibility.IMMEDIATE
    limits: Limits = Limits()

    def support(self, feature: Feature) -> Support | None:
        if feature in self.supported:
            return Support.NATIVE
        if feature in self.emulated:
            return Support.EMULATED
        if feature is Feature.VECTOR_HYBRID and (
            self.has(Feature.TEXT_MATCH) and self.has(Feature.VECTOR_NEAREST)
        ):
            # The core fuses a text and a vector search on any such backend.
            return Support.EMULATED
        if feature is Feature.TEXT_RELAX and self.has(Feature.TEXT_MATCH):
            # The core searches again with fewer words on any such backend.
            return Support.EMULATED
        if feature in _BY_SIFT_WITH_TEXT and self.has(Feature.TEXT_MATCH):
            return Support.EMULATED
        return None

    def has(self, feature: Feature) -> bool:
        return self.support(feature) is not None

    def within(self, other: "Features") -> "Features":
        """What both offer: a feature either lacks is gone, and one either
        emulates is emulated. Limits are the stricter of each. For backends
        that ``behave_like`` another engine."""
        both = {
            feature for feature in Feature if self.has(feature) and other.has(feature)
        }
        native = {
            feature
            for feature in both
            if self.support(feature) is Support.NATIVE
            and other.support(feature) is Support.NATIVE
        }

        return replace(
            self,
            supported=frozenset(native),
            emulated=frozenset(both - native),
            limits=Limits(
                max_total_hits=_stricter(
                    self.limits.max_total_hits, other.limits.max_total_hits
                ),
                max_page_size=_stricter(
                    self.limits.max_page_size, other.limits.max_page_size
                ),
                max_boost_conditions=_stricter(
                    self.limits.max_boost_conditions,
                    other.limits.max_boost_conditions,
                ),
                max_boost_values=_stricter(
                    self.limits.max_boost_values, other.limits.max_boost_values
                ),
            ),
        )

    def as_dict(self) -> dict[str, Any]:
        groups: dict[str, Any] = {}
        for feature in Feature:
            group, _, name = feature.value.partition(".")
            groups.setdefault(group, {})[name] = self.support(feature)
        groups["write_visibility"] = self.write_visibility
        groups["limits"] = {
            "max_total_hits": self.limits.max_total_hits,
            "max_page_size": self.limits.max_page_size,
            "max_boost_conditions": self.limits.max_boost_conditions,
            "max_boost_values": self.limits.max_boost_values,
        }
        return groups


def _stricter(*limits: int | None) -> int | None:
    known = [limit for limit in limits if limit is not None]
    return min(known) if known else None
