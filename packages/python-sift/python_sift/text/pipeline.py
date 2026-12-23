"""Run a field's analyzer where the engine has no custom token pipeline."""

import unicodedata
from collections.abc import Iterator

from python_sift.text import languages
from python_sift.text.analysis import FILTERS, TOKENIZERS, Analyzer, Stage, Step
from python_sift.text.normalizers import STEPS
from python_sift.text.words import WORD

# Common function words, not the index's configurable ignored words. Like
# each engine's own list these apply only at a recipe's stop step.
_STOP = {
    code: frozenset(words.split())
    for code, words in {
        "ar": "في من على إلى عن أن أو و هذا هذه هو هي التي الذي كان ما لا",
        "da": "af at de den der det en er et for fra i med og på som til",
        "de": "aber als am an auf aus bei das dem den der des die ein eine einer für im in ist mit oder und von zu",
        "en": "a an and are as at be but by for from in into is it no not of on or such that the their then there these they this to was will with",
        "es": "a al con de del el en es la las los o para por que se un una y",
        "fi": "ei että hän ja jos kun kuin myös ne niin on se tai tämä vaan",
        "fr": "à au aux avec ce ces dans de des du en et la le les ou par pour que un une",
        "hu": "a az egy el és hogy is meg mint nem vagy van volt",
        "it": "a al con da dei del della di e gli i il in la le lo o per un una",
        "nl": "aan als bij dat de den der die dit een en er het hij in is met niet of om op te tot uit van voor was zijn",
        "no": "av at de den det en er et for fra i med og på som til",
        "pt": "a ao as com da das de do dos e em na no o os ou para por que um uma",
        "ro": "a al ale cu de din este în la o pe pentru sau se un una și",
        "ru": "а без в во для до за и из или к как на не о от по с у что это",
        "sv": "att av de den det en ett för från i med och på som till är",
        "tr": "ama bu bir da de için ile mi ne o ve veya ya",
    }.items()
}


def _parts(word: str) -> Iterator[str]:
    """Keep the original, its joined spelling and its parts, in that order."""
    parts = []
    start = 0
    previous = ""
    for i, char in enumerate(word):
        if unicodedata.category(char).startswith("M"):
            continue
        if not char.isalnum():
            if start < i:
                parts.append(word[start:i])
            start = i + 1
        elif start < i and (
            previous.isdigit() != char.isdigit()
            or (previous.islower() and char.isupper())
        ):
            parts.append(word[start:i])
            start = i
        previous = char
    if start < len(word):
        parts.append(word[start:])
    yield from dict.fromkeys((word, "".join(parts), *parts))


def _apply(step: Step, tokens: tuple[str, ...]) -> Iterator[str]:
    match step.kind:
        case "lowercase" | "asciifolding":
            yield from map(STEPS[step.kind], tokens)
        case "unique":
            yield from dict.fromkeys(tokens)
        case "word_parts":
            for word in tokens:
                yield from _parts(word)
        case "stop":
            ignored = _STOP.get(step.option("language"), _STOP["en"])
            yield from (word for word in tokens if word.casefold() not in ignored)
        case "stemmer":
            import snowballstemmer

            language = (
                languages.get(step.option("language")) or languages.LANGUAGES["en"]
            )
            yield from snowballstemmer.stemmer(language.name.lower()).stemWords(
                list(tokens)
            )
        case "prefixes" | "length" | "infixes":
            low, high = int(step.option("min")), int(step.option("max"))
            for word in tokens:
                if step.kind == "infixes":
                    for start in range(len(word) - low + 1):
                        for n in range(low, min(high, len(word) - start) + 1):
                            yield word[start : start + n]
                    if not low <= len(word) <= high:
                        yield word
                elif step.kind == "prefixes":
                    for n in range(max(low, 1), min(high, len(word)) + 1):
                        yield word[:n]
                elif low <= len(word) <= high:
                    yield word


def stages(analyzer: Analyzer, text: str, searching: bool) -> Iterator[Stage]:
    tokenizer = TOKENIZERS[analyzer.tokenizer.kind]
    if tokenizer.name == "keyword":
        tokens = (text,) if text else ()
    elif tokenizer.name == "whitespace":
        tokens = tuple(text.split())
    else:
        tokens = tuple(WORD.findall(text))
    yield Stage(tokenizer.label, tokenizer.explanation, tokens)
    for step in analyzer.search_filters if searching else analyzer.filters:
        kind = FILTERS[step.kind]
        tokens = tuple(filter(None, _apply(step, tokens)))
        yield Stage(kind.label, kind.explanation, tokens)


def tokens(analyzer: Analyzer, text: str, *, searching: bool) -> tuple[str, ...]:
    *_, final = stages(analyzer, text, searching)
    return final.tokens
