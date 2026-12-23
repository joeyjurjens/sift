"""Analyzer tokens in FTS5, separate from the vocabulary of original words."""

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.features import Feature, Features
from python_sift.display import highlight
from python_sift.query.nodes import Autocomplete, Match, Phrase
from python_sift.text import pipeline, readers
from python_sift.text.analysis import Analyzer, Step
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.schema.index import Index

# FTS5 silently truncates words at 32 KiB. Keep long values as a quoted
# sequence of chunks, with space for the boundary characters.
_CHUNK = 32 * 1024 - 2


def for_index(index: type["Index"], features: Features) -> dict[str, Analyzer]:
    if not features.has(Feature.TEXT_ANALYZERS):
        return {}
    return {
        name: analyzer
        for name, field in index.get_fields().items()
        if field.searchable and (analyzer := field.element.analyzer)
    }


def field(name: str) -> str:
    return f"#tokens:{name}"


def key(token: str, *, prefix: bool = False) -> str:
    # FTS5 must not fold case, split punctuation or stem the tokens again.
    # Boundaries also keep trigram from finding a substring of a longer key.
    # Avoid a trailing 'e' or 'ed' in prefixes when Porter is enabled.
    body = token.encode().hex().replace("e", "g")
    if len(body) > _CHUNK:
        body = " ".join(body[i : i + _CHUNK] for i in range(0, len(body), _CHUNK))
    return f"z{body}" if prefix else f"z{body}z"


def content(analyzer: Analyzer, value: Any) -> str:
    return " ".join(
        key(token)
        for item in readers.texts(value)
        for token in pipeline.tokens(analyzer, item, searching=False)
    )


def _pieces(analyzer: Analyzer, text: str) -> Iterator[tuple[int, str]]:
    end = 0
    for word in next(pipeline.stages(analyzer, text, searching=False)).tokens:
        start = text.index(word, end)
        yield start, word
        end = start + len(word)


def _spellings(
    analyzer: Analyzer, word: str, tokens: tuple[str, ...]
) -> list[tuple[str, ...]]:
    if len(tokens) < 2:
        return [tokens] if tokens else []
    # Word parts are alternatives to the whole or joined spelling. A match
    # for "40-W" needs "40-W", "40W" or "40 W", not just any "40".
    whole = replace(
        analyzer, filters=tuple(s for s in analyzer.filters if s.kind != "word_parts")
    )
    forms = {
        token
        for spelling in (word, "".join(WORD.findall(word)).replace("_", ""))
        for token in pipeline.tokens(whole, spelling, searching=True)
    }
    ways: list[tuple[str, ...]] = [(token,) for token in tokens if token in forms]
    parts = tuple(token for token in tokens if token not in forms)
    if parts:
        ways.append(parts)
    return ways


def needs_positions(analyzer: Analyzer) -> bool:
    return any(
        step.kind in {"prefixes", "infixes", "word_parts", "stop", "length", "unique"}
        for step in analyzer.filters
    )


def _phrase(analyzer: Analyzer, text: str) -> dict[int, str]:
    if not needs_positions(analyzer):
        tokens = pipeline.tokens(analyzer, text, searching=True)
        return {0: '"' + " ".join(map(key, tokens)) + '"'} if tokens else {}
    # FTS5 puts variants at successive positions. Narrow to rows with a
    # spelling of each word, then check their positions on the source text.
    groups = []
    for piece in readers.AnalyzedReader(analyzer).typed(text):
        if piece.spellings:
            alternatives = dict.fromkeys(
                f'"{key(token)}"'
                for spelling in piece.spellings
                for position in spelling
                for token in position
            )
            groups.append("(" + " OR ".join(alternatives) + ")")
    return {0: " AND ".join(groups)} if groups else {}


def expressions(
    analyzer: Analyzer, node: Match | Autocomplete | Phrase, *, mixed: bool
) -> dict[int, str]:
    if isinstance(node, Phrase):
        return _phrase(analyzer, node.text)
    pieces = list(_pieces(analyzer, node.text))
    # Account for unique in the order it appears in the recipe, across
    # the whole query rather than just within each tokenizer word.
    remaining = None
    if any(step.kind == "unique" for step in analyzer.search_filters):
        remaining = Counter(pipeline.tokens(analyzer, node.text, searching=True))
    terms = {}
    for i, (start, word) in enumerate(pieces):
        tokens = pipeline.tokens(analyzer, word, searching=True)
        if remaining is not None:
            tokens = tuple(token for token in tokens if remaining[token] > 0)
            remaining.subtract(tokens)
        ways = _spellings(analyzer, word, tokens)
        if not ways:
            continue
        queries = ['"' + " ".join(map(key, way)) + '"' for way in ways]
        if i == len(pieces) - 1 and (
            isinstance(node, Autocomplete) or node.prefix_last
        ):
            if isinstance(node, Autocomplete):
                queries.clear()
            for way in ways:
                keys = [*map(key, way[:-1]), key(way[-1], prefix=True)]
                queries.append('"' + " ".join(keys) + '"*')
        # A match for one whitespace token like "AB-12" covers both words
        # when another field reads "AB" and "12" separately.
        positions = [start + m.start() for m in WORD.finditer(word)] if mixed else []
        for position in positions or [start]:
            terms[position] = " OR ".join(queries)
    return terms


def recipe(analyzer: Analyzer) -> str:
    return json.dumps(
        [analyzer.tokenizer.kind, [(s.kind, dict(s.options)) for s in analyzer.filters]]
    )


def _analyzer(recipe: str) -> Analyzer:
    tokenizer, filters = json.loads(recipe)
    return Analyzer("sqlite", Step(tokenizer), tuple(Step(*s) for s in filters))


def has_phrase(value: str, recipe: str, text: str) -> bool:
    reader = readers.AnalyzedReader(_analyzer(recipe))
    phrase = reader.typed(text)
    return any(
        reader.stored(item).has_phrase(phrase)
        for item in readers.texts(json.loads(value))
    )


def _marked_tokens(marked: str) -> Iterator[tuple[str, bool]]:
    # A phrase can cover several tokens, and trigram marks only the
    # matching part of a prefix rather than the whole token.
    inside = False
    for token in marked.split():
        matched = inside or highlight.START in token
        inside = matched and highlight.END not in token
        yield token.replace(highlight.START, "").replace(highlight.END, ""), matched


def restore(marked: str | None, value: str, recipe: str) -> str | None:
    if not marked:
        return None
    analyzer = _analyzer(recipe)
    indexed = _marked_tokens(marked)
    current = next(indexed, None)
    # A source word can produce no tokens or many. Reanalyse only the fields
    # being highlighted instead of storing an offset for every generated token.
    fragments = []
    for item in readers.texts(json.loads(value)):
        start = 0
        for position, word in _pieces(analyzer, item):
            fragments.append(item[start:position])
            matched = False
            for token in content(analyzer, word).split():
                # The unique filter can drop repeats across source words.
                if current is not None and current[0] == token:
                    matched |= current[1]
                    current = next(indexed, None)
            if matched:
                fragments.append(f"{highlight.START}{word}{highlight.END}")
            else:
                fragments.append(word)
            start = position + len(word)
        fragments.append(item[start:] + "\n")
    return "".join(fragments).removesuffix("\n")
