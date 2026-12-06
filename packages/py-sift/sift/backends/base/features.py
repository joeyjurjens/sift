from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any


class Feature(StrEnum):
    """Capabilities a backend may offer.

    Values are dotted so they group naturally ("text.*", "facets.*") when
    exposed as data to the admin or to other tools.
    """

    TEXT_MATCH = "text.match"
    TEXT_PHRASE = "text.phrase"
    TEXT_FUZZY = "text.fuzzy"
    ANALYZERS = "text.analyzers"
    """Custom analyzers (``sift.text.analysis``) on text fields, and previews of them."""
    TEXT_LANGUAGE = "text.language"
    """Text fields analysed in their own ``language`` (stemming per field)."""
    TEXT_AUTOCOMPLETE = "text.autocomplete"
    PINNED = "text.pinned"
    STOPWORDS = "text.stopwords"
    """The engine leaves stopwords out itself (``set_stopwords``); without
    it, sift removes them from queries instead."""
    SYNONYMS = "text.synonyms"
    """The engine applies synonym rules itself (``set_synonyms``); without
    it, sift expands queries instead."""
    FILTER_STARTSWITH = "filters.startswith"
    FILTER_NESTED = "filters.nested"
    """Conditions matched within one element of a nested field (``match()``)."""
    FILTER_GEO = "filters.geo"
    FILTER_GEO_POLYGON = "filters.geo_polygon"
    """Points inside a polygon (``within_polygon()``)."""
    SORT_GEO = "sorting.geo_distance"
    RANKING_BOOST = "ranking.boost"
    COLLAPSE = "results.collapse"
    """One hit per value of a field (``Search.collapse()``)."""
    USER_SYNTAX = "text.user_syntax"
    """The engine reads ``UserQuery`` syntax itself; otherwise sift parses it."""
    MORE_LIKE_THIS = "text.more_like_this"
    """A native "more like this" query; others emulate ``similar_to()``."""
    ANALYZE = "text.analyze"
    """``backend.analyze()``: the tokens the engine makes of some text."""
    SUGGEST = "text.suggest"
    """Spelling suggestions: ``Search.suggest()``."""
    FACET_TERMS = "facets.terms"
    FACET_DISJUNCTIVE = "facets.disjunctive"
    FACET_HISTOGRAM = "facets.histogram"
    FACET_RANGES = "facets.ranges"
    FACET_STATS = "facets.stats"
    FACET_SEARCH = "facets.search"
    """Searching within a facet's values (``facet_values()``)."""
    HIGHLIGHT = "highlight"
    ATOMIC_REBUILD = "indexing.atomic_rebuild"
    NATIVE_VARIANTS = "indexing.native_variants"
    """The engine fills text variants (``Field(variant_of=...)``) from their
    field's value itself, so documents carry it once; see
    ``sift.backends.base.variants``. Without it, sift fills them when indexing."""
    CURSOR_PAGINATION = "pagination.cursor"
    SNAPSHOT = "cursor.snapshot"
    """Paging over a point-in-time view of the index (``snapshot()``)."""
    CURSOR_BY_RELEVANCE = "pagination.cursor_by_relevance"
    """Cursors also work for searches ordered by relevance (score)."""
    VECTOR_SEARCH = "vectors.nearest"
    HYBRID_SEARCH = "vectors.hybrid"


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
    max_total_hits: int | None = None
    """How deep paging can go: page x page size may not exceed it."""
    max_page_size: int | None = None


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
        if feature is Feature.HYBRID_SEARCH and (
            self.has(Feature.TEXT_MATCH) and self.has(Feature.VECTOR_SEARCH)
        ):
            # The core fuses a text and a vector search on any such backend.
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
            ),
        )

    def as_dict(self) -> dict[str, Any]:
        groups: dict[str, Any] = {}
        for feature in Feature:
            group, _, name = feature.value.rpartition(".")
            target = groups.setdefault(group, {}) if group else groups
            target[name] = self.support(feature)
        groups["write_visibility"] = self.write_visibility
        groups["limits"] = {
            "max_total_hits": self.limits.max_total_hits,
            "max_page_size": self.limits.max_page_size,
        }
        return groups


def _stricter(*limits: int | None) -> int | None:
    known = [limit for limit in limits if limit is not None]
    return min(known) if known else None
