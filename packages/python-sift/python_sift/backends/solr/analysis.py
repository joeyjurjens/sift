"""Configured analyzers (``python_sift.text.analysis``) as Solr field types."""

import hashlib
from typing import Any

from python_sift.backends.solr.values import Json
from python_sift.exceptions import ConfigurationError
from python_sift.text import languages
from python_sift.text.analysis import FILTERS, TOKENIZERS, Analyzer, Stage, Step

_TOKENIZERS = {
    "standard": "standard",
    "whitespace": "whitespace",
    "keyword": "keyword",
}
SNOWBALL_STOPWORDS = frozenset(
    {"da", "de", "es", "fi", "fr", "hu", "it", "nl", "no", "pt", "ru", "sv"}
)
"""Languages whose stopword file in Solr's ``_default`` configset is in
Snowball format; the others are plain word lists."""


def language_type(language: languages.Language) -> str:
    """The ``_default`` configset's field type for a language: it stems,
    with the language's stopwords."""
    return f"text_{language.code}"


def token_filters(step: Step, *, indexing: bool) -> list[Json]:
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
        case "infixes":
            return [
                {
                    "name": "nGram",
                    "minGramSize": str(step.option("min")),
                    "maxGramSize": str(step.option("max")),
                    "preserveOriginal": "true",
                }
            ]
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


def type_name(analyzer: Analyzer) -> str:
    """The field type: named by content, so a changed analyzer is a new type."""
    digest = hashlib.sha256(analyzer.fingerprint.encode()).hexdigest()[:8]
    return f"sift_an_{analyzer.name}_{digest}"


def field_type(analyzer: Analyzer, *, managed: str | None = None) -> Json:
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
            filters += token_filters(step, indexing=indexing)
        filters += lists
        return {
            "tokenizer": {"name": _TOKENIZERS[analyzer.tokenizer.kind]},
            "filters": filters,
        }

    return {
        "name": type_name(analyzer),
        "class": "solr.TextField",
        "positionIncrementGap": "100",
        "indexAnalyzer": chain(analyzer.filters, indexing=True),
        "queryAnalyzer": chain(analyzer.search_filters, indexing=False),
    }


def stages(
    analyzer: Analyzer, response: list[Any], *, searching: bool = False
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
        for part in token_filters(step, indexing=not searching):
            labels.append(
                None
                if part["name"] == "flattenGraph"
                else (kind.label, kind.explanation)
            )
    token_lists = [stage for stage in response if isinstance(stage, list)]
    return [
        Stage(label[0], label[1], tuple(str(token["text"]) for token in tokens))
        for label, tokens in zip(labels, token_lists, strict=False)
        if label is not None
    ]
