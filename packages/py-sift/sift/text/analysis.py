"""Analyzers: how text becomes the tokens a search compares.

When a document is indexed, and again when someone searches, text is cut
into words (the tokenizer) and each word is changed in steps (filters):
lowercased, stripped of accents, stemmed, turned into prefixes. A search
matches a document where their tokens meet, so the analyzer decides what
"matches" means.

An ``Analyzer`` here is portable: named steps, each explained, which
engines that support custom analysis translate into their own form
(Elasticsearch and OpenSearch: a custom analyzer; Solr: a field type).
Engines without custom analysis (Meilisearch, Typesense, PostgreSQL) use
their own, configured per language.

    sift.text.analysis.Analyzer(
        "product_names",
        tokenizer=sift.text.analysis.Step("standard"),
        filters=(Step("lowercase"), Step("asciifolding"), Step("prefixes", {"min": 2})),
    )

Steps that only make sense on stored text (``prefixes``) are left out when
analysing searches, so "lamp" finds "lamp" and "lampshade" without also
matching everything that starts with "la".
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sift.exceptions import ConfigurationError
from sift.text import languages

type Json = dict[str, Any]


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
            "word_parts",
            "Split and join word parts",
            "Splits words at case changes, digits and hyphens, and also keeps them "
            "joined, so “40W”, “40 W” and “40-w” meet. Useful for product codes.",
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
            example=("Wireless headphones", "wire head"),
        ),
        Analyzer(
            "exact_insensitive",
            tokenizer=Step("keyword"),
            filters=(Step("lowercase"), Step("asciifolding")),
            label="Exact value",
            good_for="Tags, colours, e-mail addresses: whole, any case",
            example=("Dark Grey", "dark grey"),
        ),
        Analyzer(
            "product_codes",
            tokenizer=Step("whitespace"),
            filters=(Step("word_parts"), Step("lowercase"), Step("unique")),
            label="Product codes",
            good_for="SKUs and model numbers, however they're typed",
            example=("WD-40 Spray", "wd40"),
        ),
    ]
}


def _language(code: Any, default: str = "english") -> str:
    language = languages.get(code)
    return language.elasticsearch if language else default


def elasticsearch_filter(step: Step) -> str | Json:
    """A step as an Elasticsearch/OpenSearch token filter (a name or a definition)."""
    match step.kind:
        case "lowercase" | "asciifolding" | "unique":
            return step.kind
        case "stop":
            return {
                "type": "stop",
                "stopwords": f"_{_language(step.option('language'))}_",
            }
        case "stemmer":
            return {"type": "stemmer", "language": _language(step.option("language"))}
        case "prefixes":
            return {
                "type": "edge_ngram",
                "min_gram": int(step.option("min")),
                "max_gram": int(step.option("max")),
            }
        case "word_parts":
            return {
                "type": "word_delimiter_graph",
                "preserve_original": True,
                "catenate_all": True,
            }
        case "length":
            return {
                "type": "length",
                "min": int(step.option("min")),
                "max": int(step.option("max")),
            }
    raise ConfigurationError(f"No Elasticsearch filter for {step.kind!r}.")


def elasticsearch_definition(analyzer: Analyzer) -> Json:
    """The ``analysis`` settings for ``analyzer``: a custom analyzer named
    ``sift_<name>`` (plus ``sift_<name>_search`` when searches skip steps),
    with its filters defined alongside."""
    filters: Json = {}

    def names(steps: tuple[Step, ...]) -> list[str]:
        named = []
        for step in steps:
            spec = elasticsearch_filter(step)
            if isinstance(spec, str):
                named.append(spec)
            else:
                # Named by content, so every process names it alike.
                digest = hashlib.sha256(
                    json.dumps(spec, sort_keys=True).encode()
                ).hexdigest()[:8]
                key = f"{analyzer.name}_{step.kind}_{digest}"
                filters[key] = spec
                named.append(key)
        return named

    analyzers: Json = {
        engine_name(analyzer): {
            "type": "custom",
            "tokenizer": analyzer.tokenizer.kind,
            "filter": names(analyzer.filters),
        }
    }
    if analyzer.splits_searches:
        analyzers[search_name(analyzer)] = {
            "type": "custom",
            "tokenizer": analyzer.tokenizer.kind,
            "filter": names(analyzer.search_filters),
        }
    return {"analyzer": analyzers, "filter": filters}


def engine_name(analyzer: Analyzer) -> str:
    """The name engines know it by: prefixed, so it can't shadow a built-in
    analyzer such as ``standard``."""
    return f"sift_{analyzer.name}"


def search_name(analyzer: Analyzer) -> str:
    """The analyzer searches use: the same, or one without index-only steps."""
    name = engine_name(analyzer)
    return f"{name}_search" if analyzer.splits_searches else name


@dataclass(frozen=True)
class Stage:
    """One step of an analysis, and the tokens after it."""

    label: str
    explanation: str
    tokens: tuple[str, ...]


def elasticsearch_explain_request(
    analyzer: Analyzer, text: str, *, searching: bool = False
) -> Json:
    """An ``_analyze`` request that shows the tokens after every step,
    without an index: the analyzer is given inline."""
    steps = analyzer.search_filters if searching else analyzer.filters
    return {
        "tokenizer": analyzer.tokenizer.kind,
        "filter": [elasticsearch_filter(step) for step in steps],
        "text": text,
        "explain": True,
    }


def elasticsearch_stages(
    analyzer: Analyzer, response: Json, *, searching: bool = False
) -> list[Stage]:
    """The steps of an explained ``_analyze`` response, labelled."""
    detail = response["detail"]
    tokenizer = TOKENIZERS[analyzer.tokenizer.kind]
    stages = [
        Stage(
            tokenizer.label,
            tokenizer.explanation,
            tuple(token["token"] for token in detail["tokenizer"]["tokens"]),
        )
    ]
    steps = analyzer.search_filters if searching else analyzer.filters
    for step, result in zip(steps, detail.get("tokenfilters", []), strict=False):
        kind = FILTERS[step.kind]
        stages.append(
            Stage(
                kind.label,
                kind.explanation,
                tuple(token["token"] for token in result["tokens"]),
            )
        )
    return stages


SOLR_TOKENIZERS = {
    "standard": "standard",
    "whitespace": "whitespace",
    "keyword": "keyword",
}
SNOWBALL_STOPWORDS = frozenset(
    {"da", "de", "es", "fi", "fr", "hu", "it", "nl", "no", "pt", "ru", "sv"}
)
"""Languages whose stopword file in Solr's ``_default`` configset is in
Snowball format; the others are plain word lists."""


def solr_filters(step: Step, *, indexing: bool) -> list[Json]:
    """A step as Solr token filters (by their short names)."""
    match step.kind:
        case "lowercase":
            return [{"name": "lowercase"}]
        case "asciifolding":
            return [{"name": "asciiFolding"}]
        case "unique":
            return [{"name": "removeDuplicates"}]
        case "stop":
            code = str(step.option("language"))
            spec: Json = {
                "name": "stop",
                "words": f"lang/stopwords_{code}.txt",
                "ignoreCase": "true",
            }
            if code in SNOWBALL_STOPWORDS:
                spec["format"] = "snowball"
            return [spec]
        case "stemmer":
            language = (
                languages.get(step.option("language")) or languages.LANGUAGES["en"]
            )
            return [{"name": "snowballPorter", "language": language.name}]
        case "prefixes":
            return [
                {
                    "name": "edgeNGram",
                    "minGramSize": str(step.option("min")),
                    "maxGramSize": str(step.option("max")),
                }
            ]
        case "word_parts":
            parts: list[Json] = [
                {
                    "name": "wordDelimiterGraph",
                    "preserveOriginal": "1",
                    "catenateAll": "1",
                }
            ]
            if indexing:
                # Graph filters need flattening before indexing.
                parts.append({"name": "flattenGraph"})
            return parts
        case "length":
            return [
                {
                    "name": "length",
                    "min": str(step.option("min")),
                    "max": str(step.option("max")),
                }
            ]
    raise ConfigurationError(f"No Solr filter for {step.kind!r}.")


def solr_type_name(analyzer: Analyzer) -> str:
    """The field type: named by content, so a changed analyzer is a new type."""
    digest = hashlib.sha256(analyzer.fingerprint.encode()).hexdigest()[:8]
    return f"sift_an_{analyzer.name}_{digest}"


def solr_field_type(analyzer: Analyzer, *, managed: str | None = None) -> Json:
    """A Solr field type for ``analyzer``: its steps at index time, the
    search steps at query time. ``managed`` names managed stopword and
    synonym lists to apply to searches, before any stemming."""

    def chain(steps: tuple[Step, ...], *, indexing: bool) -> Json:
        filters: list[Json] = []
        lists = (
            []
            if indexing or managed is None
            else [
                {"name": "managedStop", "managed": managed},
                {"name": "managedSynonymGraph", "managed": managed},
            ]
        )
        for step in steps:
            if lists and step.kind in ("stop", "stemmer", "prefixes", "word_parts"):
                filters += lists
                lists = []
            filters += solr_filters(step, indexing=indexing)
        filters += lists
        return {
            "tokenizer": {"name": SOLR_TOKENIZERS[analyzer.tokenizer.kind]},
            "filters": filters,
        }

    return {
        "name": solr_type_name(analyzer),
        "class": "solr.TextField",
        "positionIncrementGap": "100",
        "indexAnalyzer": chain(analyzer.filters, indexing=True),
        "queryAnalyzer": chain(analyzer.search_filters, indexing=False),
    }


def solr_stages(
    analyzer: Analyzer, stages: list[Any], *, searching: bool = False
) -> list[Stage]:
    """The steps of Solr's field analysis response, labelled.

    Solr lists the tokens after the tokenizer and after every filter, in
    order; previews use a type without managed lists, so they line up with
    the analyzer's steps (flattening, not a step of its own, is skipped).
    """
    tokenizer = TOKENIZERS[analyzer.tokenizer.kind]
    labels: list[tuple[str, str] | None] = [(tokenizer.label, tokenizer.explanation)]
    for step in analyzer.search_filters if searching else analyzer.filters:
        kind = FILTERS[step.kind]
        for part in solr_filters(step, indexing=not searching):
            labels.append(
                None
                if part["name"] == "flattenGraph"
                else (kind.label, kind.explanation)
            )
    token_lists = [stage for stage in stages if isinstance(stage, list)]
    return [
        Stage(label[0], label[1], tuple(str(token["text"]) for token in tokens))
        for label, tokens in zip(labels, token_lists, strict=False)
        if label is not None
    ]
