"""Configured analyzers (``python_sift.text.analysis``) as Elasticsearch and
OpenSearch custom analyzers."""

import hashlib
import json
from typing import Any

from python_sift.exceptions import ConfigurationError
from python_sift.text import languages
from python_sift.text.analysis import FILTERS, TOKENIZERS, Analyzer, Stage, Step

type Json = dict[str, Any]


def language_analyzer(language: languages.Language) -> str:
    """The engines' built-in analyzer for a language, which also names its
    stemmer and stopword list: the language's English name, lowercased."""
    return language.name.lower()


def _language(code: Any, default: str = "english") -> str:
    language = languages.get(code)
    return language_analyzer(language) if language else default


def token_filter(step: Step) -> str | Json:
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
        case "infixes":
            return {
                "type": "ngram",
                "min_gram": int(step.option("min")),
                "max_gram": int(step.option("max")),
                "preserve_original": True,
            }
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


def definition(analyzer: Analyzer) -> Json:
    """The ``analysis`` settings for ``analyzer``: a custom analyzer named
    ``sift_<name>`` (plus ``sift_<name>_search`` when searches skip steps),
    with its filters defined alongside."""
    filters: Json = {}

    def names(steps: tuple[Step, ...]) -> list[str]:
        named = []
        for step in steps:
            spec = token_filter(step)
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
        analyzer_name(analyzer): {
            "type": "custom",
            "tokenizer": analyzer.tokenizer.kind,
            "filter": names(analyzer.filters),
        }
    }
    if analyzer.splits_searches:
        analyzers[search_analyzer_name(analyzer)] = {
            "type": "custom",
            "tokenizer": analyzer.tokenizer.kind,
            "filter": names(analyzer.search_filters),
        }
    return {"analyzer": analyzers, "filter": filters}


def analyzer_name(analyzer: Analyzer) -> str:
    """The name engines know it by: prefixed, so it can't shadow a built-in
    analyzer such as ``standard``."""
    return f"sift_{analyzer.name}"


def search_analyzer_name(analyzer: Analyzer) -> str:
    """The analyzer searches use: the same, or one without index-only steps."""
    name = analyzer_name(analyzer)
    return f"{name}_search" if analyzer.splits_searches else name


def explain_request(analyzer: Analyzer, text: str, *, searching: bool = False) -> Json:
    """An ``_analyze`` request that shows the tokens after every step,
    without an index: the analyzer is given inline."""
    steps = analyzer.search_filters if searching else analyzer.filters
    return {
        "tokenizer": analyzer.tokenizer.kind,
        "filter": [token_filter(step) for step in steps],
        "text": text,
        "explain": True,
    }


def stages(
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
