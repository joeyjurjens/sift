"""Analyzers: how text becomes the tokens a search compares.

When a document is indexed, and again when someone searches, text is cut
into words (the tokenizer) and each word is changed in steps (filters):
lowercased, stripped of accents, stemmed, turned into prefixes. A search
matches a document where their tokens meet, so the analyzer decides what
"matches" means.

An ``Analyzer`` here is portable: named steps, each explained, which
engines that support custom analysis translate into their own form
(Elasticsearch and OpenSearch: a custom analyzer, in
``python_sift.backends.esfamily.analysis``; Solr: a field type, in
``python_sift.backends.solr.analysis``).
Where the engine has no custom analysis, sift runs the recipe in Python
(``python_sift.text.pipeline``).

    sift.text.analysis.Analyzer(
        "titles_as_typed",
        tokenizer=sift.text.analysis.Step("standard"),
        filters=(Step("lowercase"), Step("asciifolding"), Step("prefixes", {"min": 2})),
    )

Steps that only make sense on stored text (``prefixes``) are left out when
analysing searches, so "lamp" finds "lamp" and "lampshade" without also
matching everything that starts with "la".
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from python_sift.exceptions import ConfigurationError

type OptionKind = Literal["language", "integer", "boolean"]


@dataclass(frozen=True)
class Option:
    name: str
    label: str
    kind: OptionKind
    """What the option's value is, so an admin can offer the right input."""
    default: Any = None


@dataclass(frozen=True)
class Kind:
    """What a step does, explained for people choosing one."""

    name: str
    label: str
    explanation: str
    example: str
    """Input → output, e.g. ``Lamps → lamps``."""
    options: tuple[Option, ...] = ()
    index_only: bool = False
    """Applied when storing text, not to searches (prefixes)."""


TOKENIZERS: dict[str, Kind] = {
    kind.name: kind
    for kind in [
        Kind(
            "standard",
            "Words",
            "Splits text into words at spaces and punctuation, following Unicode's "
            "word rules. The usual choice.",
            "Desk-lamp, 40W! → Desk · lamp · 40W",
        ),
        Kind(
            "whitespace",
            "At spaces only",
            "Splits at spaces only, keeping punctuation inside words: useful for "
            "codes like “AB-12/3”.",
            "AB-12/3 red → AB-12/3 · red",
        ),
        Kind(
            "keyword",
            "Whole value",
            "Keeps the whole text as one token, e.g. for exact matches that ignore "
            "case and accents.",
            "Dark Green → Dark Green",
        ),
    ]
}

FILTERS: dict[str, Kind] = {
    kind.name: kind
    for kind in [
        Kind(
            "lowercase",
            "Lowercase",
            "Makes every word lowercase, so capitals don't matter.",
            "Lamp → lamp",
        ),
        Kind(
            "asciifolding",
            "Ignore accents",
            "Replaces accented letters by plain ones, so “cafe” finds “café”.",
            "Café crème → Cafe creme",
        ),
        Kind(
            "stop",
            "Leave out stopwords",
            "Leaves out a language's most common words (“the”, “de”, “het”), which "
            "would match nearly everything.",
            "the lamp → lamp",
            (Option("language", "Language", "language", "en"),),
        ),
        Kind(
            "stemmer",
            "Stemming",
            "Reduces words to their stem in a language, so plurals and conjugations "
            "match: “lamps” finds “lamp”. Can be too eager: “organ” and "
            "“organization” may meet.",
            "lamps → lamp",
            (Option("language", "Language", "language", "en"),),
        ),
        Kind(
            "prefixes",
            "Prefixes (search as you type)",
            "Also stores the start of each word, so typing “lam” finds “lamp”. "
            "Only applied to stored text, not to searches. Makes the index bigger.",
            "lamp → la · lam · lamp",
            (
                Option("min", "Shortest prefix", "integer", 2),
                Option("max", "Longest prefix", "integer", 15),
            ),
            index_only=True,
        ),
        Kind(
            "infixes",
            "Match inside words",
            "Stores pieces from anywhere in each word, including compound words. "
            "Makes the index much bigger. Searches still use whole typed words.",
            "bookcase → boo · ook · okc · kca · cas · ase · book · …",
            (
                Option("min", "Shortest piece", "integer", 3),
                Option("max", "Longest piece", "integer", 8),
            ),
            index_only=True,
        ),
        Kind(
            "word_parts",
            "Split and join word parts",
            "Splits words at case changes, digits and hyphens, and also keeps them "
            "joined, so “40W”, “40 W” and “40-w” meet.",
            "40W → 40W · 40 · W",
        ),
        Kind(
            "length",
            "Leave out short or long words",
            "Leaves out words shorter or longer than these lengths.",
            "a lamp → lamp (shortest 2)",
            (
                Option("min", "Shortest", "integer", 2),
                Option("max", "Longest", "integer", 50),
            ),
        ),
        Kind(
            "unique",
            "Remove repeats",
            "Keeps each token once, e.g. after word parts or folding produced the "
            "same token twice.",
            "lamp · lamp → lamp",
        ),
    ]
}


@dataclass(frozen=True)
class Step:
    kind: str
    options: Mapping[str, Any] = field(default_factory=dict)

    def option(self, name: str) -> Any:
        info = TOKENIZERS.get(self.kind) or FILTERS[self.kind]
        default = next((o.default for o in info.options if o.name == name), None)
        return self.options.get(name, default)


@dataclass(frozen=True)
class Analyzer:
    """A named analysis recipe: a tokenizer, then filters in order."""

    name: str
    tokenizer: Step = Step("standard")
    filters: tuple[Step, ...] = ()
    label: str = ""
    good_for: str = ""
    example: tuple[str, str] | None = None
    """Stored text and a search that finds it, to show what the recipe does."""

    def __post_init__(self) -> None:
        if self.tokenizer.kind not in TOKENIZERS:
            raise ConfigurationError(f"Unknown tokenizer {self.tokenizer.kind!r}.")
        for step in self.filters:
            if step.kind not in FILTERS:
                raise ConfigurationError(f"Unknown analysis step {step.kind!r}.")
            if step.kind == "infixes":
                if not 1 <= int(step.option("min")) <= int(step.option("max")) <= 32:
                    raise ConfigurationError(
                        "Infix lengths must satisfy 1 ≤ min ≤ max ≤ 32."
                    )
                if sum(s.kind in ("prefixes", "infixes") for s in self.filters) > 1:
                    raise ConfigurationError(
                        "Use infixes on a separate field from other n-grams."
                    )

    @property
    def search_filters(self) -> tuple[Step, ...]:
        """The filters applied to searches: all but the index-only ones."""
        return tuple(step for step in self.filters if not FILTERS[step.kind].index_only)

    @property
    def splits_searches(self) -> bool:
        """Whether searches are analysed differently from stored text."""
        return len(self.search_filters) != len(self.filters)

    @property
    def fingerprint(self) -> str:
        parts = [self.tokenizer.kind] + [
            f"{step.kind}{sorted(step.options.items())}" for step in self.filters
        ]
        return "|".join(parts)


PRESETS: dict[str, Analyzer] = {
    preset.name: preset
    for preset in [
        Analyzer(
            "standard",
            filters=(Step("lowercase"),),
            label="Standard",
            good_for="Short text searched by whole words: titles, labels",
            example=("Blue Denim Jacket", "jacket"),
        ),
        Analyzer(
            "names",
            filters=(Step("lowercase"), Step("asciifolding")),
            label="Names",
            good_for="People, places and brands, typed without accents",
            example=("Zoë Saldaña", "zoe saldana"),
        ),
        Analyzer(
            "language",
            filters=(
                Step("lowercase"),
                Step("asciifolding"),
                Step("stop", {"language": "en"}),
                Step("stemmer", {"language": "en"}),
            ),
            label="Language",
            good_for="Prose: articles, descriptions, reviews",
            example=("Running shoes for the winter", "run shoe"),
        ),
        Analyzer(
            "search_as_you_type",
            filters=(Step("lowercase"), Step("asciifolding"), Step("prefixes")),
            label="Search as you type",
            good_for="Search boxes that find results while typing",
            example=("Lighthouse keepers", "light kee"),
        ),
        Analyzer(
            "exact_insensitive",
            tokenizer=Step("keyword"),
            filters=(Step("lowercase"), Step("asciifolding")),
            label="Exact value",
            good_for="Tags, colours, e-mail addresses: whole, any case",
            example=("Dark Grey", "dark grey"),
        ),
    ]
}


@dataclass(frozen=True)
class Stage:
    """One step of an analysis, and the tokens after it."""

    label: str
    explanation: str
    tokens: tuple[str, ...]
