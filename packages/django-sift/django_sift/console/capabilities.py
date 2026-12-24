"""What the engines behind a console page can do, so the page offers only
what works on them.

A page about one index asks the index's backends (``of_index``); a page
about search as a whole asks every configured backend (``configured``).
Something counts as possible when any of them can do it: a setting that
works on one of an index's two engines still does something. A backend
that can't be created (misconfigured, its client not installed) can do
nothing.

Pages and templates read the named answers (``can.analyzers``,
``can.languages``…) rather than asking backends themselves, so what the
console shows on which engines is decided here.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from django.utils.translation import gettext as _

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.schema.index import Index

SECTIONS: dict[str, Feature] = {
    "analyzers": Feature.TEXT_ANALYZERS,
    "ranking_rules": Feature.RANKING_BOOST_IF,
    "merchandising": Feature.RANKING_PINNED,
}
"""Console sections that only work with a feature: their key (as in the
sidebar), and the feature. Without it the section leaves the sidebar and
its pages send people back with a message."""


@dataclass(frozen=True)
class Capabilities:
    features: frozenset[Feature] = frozenset()
    """What at least one of the backends can do, natively or through sift."""
    native: frozenset[Feature] = frozenset()
    """What at least one of them does in the engine itself."""
    engines: tuple[str, ...] = ()
    """The engines' names, e.g. ``("SQLite",)``, for sentences that say
    why something isn't offered."""
    field_options: bool = False
    """Whether any of them reads a field's engine options."""
    ranking_rules: int | None = None
    """How many ranking rules count in one search, on the engine that takes
    the fewest; None without a limit."""

    def can(self, feature: Feature) -> bool:
        return feature in self.features

    def section(self, key: str) -> bool:
        """Whether a console section works here."""
        feature = SECTIONS.get(key)
        return feature is None or self.can(feature)

    @property
    def analyzers(self) -> bool:
        """Custom analyzers per field, and trying them on the engine."""
        return self.can(Feature.TEXT_ANALYZERS)

    @property
    def languages(self) -> bool:
        """Text fields read in their own language."""
        return self.can(Feature.TEXT_LANGUAGE)

    @property
    def stemming(self) -> bool:
        """A language's words also match their other forms."""
        return self.can(Feature.TEXT_STEMMING)

    @property
    def fuzzy(self) -> bool:
        """Matching despite typos."""
        return self.can(Feature.TEXT_FUZZY)

    @property
    def keyword_values(self) -> bool:
        """Keyword fields in text searches match their whole value, or its
        start, as cleaned; elsewhere the engine reads them as words."""
        return self.can(Feature.TEXT_KEYWORD_VALUES)

    @property
    def typo_rules(self) -> bool:
        """Rules for which typos an index's searches forgive."""
        return self.can(Feature.TEXT_TYPO_RULES)

    @property
    def typo_exact_words(self) -> bool:
        """Words typo rules keep exact."""
        return self.can(Feature.TEXT_TYPO_EXACT_WORDS)

    @property
    def typos_everywhere(self) -> bool:
        """Whether an engine forgives typos in every search, not only in
        fields matched despite typos (Meilisearch does)."""
        return "Meilisearch" in self.engines

    @property
    def some_words(self) -> bool:
        """Results that need a number or a share of the typed words, not
        just any or all of them."""
        return self.can(Feature.TEXT_MINIMUM_MATCH)

    @property
    def vectors(self) -> bool:
        return self.can(Feature.VECTOR_NEAREST)

    @property
    def native_synonyms(self) -> bool:
        return Feature.TEXT_SYNONYMS in self.native

    @property
    def native_stopwords(self) -> bool:
        return Feature.TEXT_STOPWORDS in self.native

    @property
    def engine_names(self) -> str:
        return listed(self.engines) or "your search engine"


def listed(engines: Iterable[str]) -> str:
    """Engines as a sentence reads them: "SQLite", "SQLite and Meilisearch"."""
    names = list(dict.fromkeys(engines))
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


ENGINE_NAMES = {"Postgres": "PostgreSQL", "Memory": "the memory backend"}
"""Engines whose class name (less "Backend") isn't how people call them."""
DATABASES = {"SQLite", "PostgreSQL"}
"""Engines that keep an index in the site's own database."""


def _engine_name(backend: object) -> str:
    name = type(backend).__name__.removesuffix("Backend")
    return ENGINE_NAMES.get(name, name)


def engine_name(alias: str) -> str:
    """The engine behind a backend, as people call it: "Elasticsearch"."""
    try:
        return _engine_name(backends[alias])
    except Exception:  # noqa: BLE001 - a backend that can't start says so elsewhere
        return ""


def stored_in(alias: str) -> str:
    """Where a backend keeps an index, as people say it: "Stored in
    Elasticsearch", "Stored in your database (PostgreSQL)". The alias
    ("default") means nothing to them, so it's never the main label."""
    try:
        engine = _engine_name(backends[alias])
    except Exception:  # noqa: BLE001 - a backend that can't start says so elsewhere
        return str(_("Stored in “%(alias)s”") % {"alias": alias})
    if engine in DATABASES:
        return str(_("Stored in your database (%(engine)s)") % {"engine": engine})
    if engine == ENGINE_NAMES["Memory"]:
        return str(_("Kept in memory, until the site restarts"))
    return str(_("Stored in %(engine)s") % {"engine": engine})


def of_backends(aliases: Iterable[str]) -> Capabilities:
    features: set[Feature] = set()
    native: set[Feature] = set()
    engines: list[str] = []
    field_options = False
    limits: list[int] = []
    for alias in aliases:
        try:
            backend = backends[alias]
        except Exception:  # noqa: BLE001, S112 - an unusable backend can do nothing
            continue
        engines.append(_engine_name(backend))
        field_options = field_options or backend.field_options
        if (most := backend.features.limits.max_boost_conditions) is not None:
            limits.append(most)
        for feature in Feature:
            support = backend.features.support(feature)
            if support is not None:
                features.add(feature)
            if support is Support.NATIVE:
                native.add(feature)
    return Capabilities(
        frozenset(features),
        frozenset(native),
        tuple(engines),
        field_options,
        min(limits, default=None),
    )


def of_index(index: type[Index]) -> Capabilities:
    return of_backends(index._meta.backends)


def configured() -> Capabilities:
    return of_backends(list(backends))
