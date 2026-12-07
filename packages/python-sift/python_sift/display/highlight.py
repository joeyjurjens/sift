"""Safe highlight markup.

Backends mark matches with two private-use characters instead of HTML, and
``render`` HTML-escapes the whole fragment before turning the markers into
``<mark>`` tags. Highlights are therefore always safe to render as HTML, even
when indexed text contains markup, whatever the engine does with it.

A last word matched as a prefix (``Match(prefix_last=True)``,
``Autocomplete``) marks only what was typed: "hen" shows
"Lars <mark>Hen</mark>riksen". Engines mark whole tokens (or, like
Meilisearch, only the prefix), so ``narrow`` makes them agree.
"""

import html
import re
from dataclasses import dataclass

from python_sift.query import syntax
from python_sift.query.nodes import Autocomplete, Match, Node, TextNode, UserQuery
from python_sift.text.normalizers import Normalizer
from python_sift.text.words import WORD, WORD_CHARACTER

START = ""
END = ""


def render(fragment: str) -> str:
    return html.escape(fragment).replace(START, "<mark>").replace(END, "</mark>")


def has_match(fragment: str | None) -> bool:
    return bool(fragment) and START in (fragment or "")


@dataclass(frozen=True)
class Snippets:
    """Cut highlights to fragments around the matches.

    About ``size`` characters each, at most ``count`` per field, cut at word
    boundaries and marked with ``…`` where text was left out.
    """

    size: int = 150
    count: int = 3


ELLIPSIS = "…"


def _balanced(fragment: str) -> str:
    """Close markers that a cut left open (a phrase match can span words)."""
    first_end, first_start = fragment.find(END), fragment.find(START)
    if first_end != -1 and (first_start == -1 or first_end < first_start):
        fragment = START + fragment
    if fragment.rfind(START) > fragment.rfind(END):
        fragment += END
    return fragment


def _cut_left(text: str, position: int) -> int:
    """Move a cut to the next word boundary, so words stay whole."""
    if position <= 0:
        return 0
    space = text.find(" ", position)
    return position if space == -1 else space + 1


def _cut_right(text: str, position: int) -> int:
    if position >= len(text):
        return len(text)
    space = text.rfind(" ", 0, position)
    return position if space == -1 else space


def snippet(marked: str, options: Snippets) -> list[str]:
    """Raw marked fragments of ``marked`` around its matches."""
    spans = []
    position = 0
    while (start := marked.find(START, position)) != -1:
        end = marked.find(END, start)
        if end == -1:
            break
        spans.append((start, end + 1))
        position = end + 1
    if not spans or len(marked) <= options.size:
        return [marked]
    windows: list[list[int]] = []
    for start, end in spans:
        padding = max(0, (options.size - (end - start)) // 2)
        window = [max(0, start - padding), min(len(marked), end + padding)]
        if windows and window[0] <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], window[1])
        else:
            windows.append(window)
    fragments = []
    for left, right in windows[: options.count]:
        cut_left, cut_right = _cut_left(marked, left), _cut_right(marked, right)
        if cut_right <= cut_left:
            cut_left, cut_right = left, right
        fragment = _balanced(marked[cut_left:cut_right].strip())
        prefix = ELLIPSIS if cut_left > 0 else ""
        suffix = ELLIPSIS if cut_right < len(marked) else ""
        fragments.append(f"{prefix}{fragment}{suffix}")
    return fragments


_FOLDING = Normalizer("lowercase", "asciifolding")
_WORD_CHARACTER = re.compile(WORD_CHARACTER)


def _fold(text: str) -> str:
    return _FOLDING(text)


@dataclass(frozen=True)
class Typed:
    """The words a search typed, folded as fields compare them (case,
    accents), and the last words typed as prefixes."""

    words: frozenset[str] = frozenset()
    prefixes: frozenset[str] = frozenset()

    @classmethod
    def of(cls, query: Node | None) -> "Typed":
        words: set[str] = set()
        prefixes: set[str] = set()
        for node in query.walk() if query is not None else ():
            if not isinstance(node, TextNode):
                continue
            if isinstance(node, UserQuery):
                parsed = syntax.parse(node.text)
                items = [item for group in parsed.groups for item in group]
                typed = [_fold(word) for item in items for word in item.words]
                prefixed = node.prefix_last and parsed.ends_in_word
            else:
                typed = [_fold(word) for word in WORD.findall(node.text)]
                prefixed = isinstance(node, Autocomplete) or (
                    isinstance(node, Match) and node.prefix_last
                )
            words.update(typed)
            if prefixed and typed:
                prefixes.add(typed[-1])
        return cls(frozenset(words), frozenset(prefixes))


_ENDINGS = ("s", "es", "ed", "ing")


def _inflects(word: str, base: str) -> bool:
    """Whether ``word`` is ``base`` with an ending ("runs", "running" of
    "run"): stemming engines match those whole, so they stay marked whole
    rather than as a prefix. Short bases are left out, since "ca" isn't a
    stem of "cats"."""
    if len(base) < 3 or not word.startswith(base):
        return False
    rest = word[len(base) :]
    if rest[:1] == base[-1] and rest[1:] in ("ing", "ed"):
        rest = rest[1:]
    return rest in _ENDINGS


def _whole(word: str, typed: Typed) -> bool:
    return word in typed.words or any(_inflects(word, base) for base in typed.words)


def _length_on(text: str, folded_length: int) -> int:
    """How many characters of ``text`` fold to ``folded_length`` characters:
    "Zoë" folds to "zoe", so the prefix "zo" is "Zo", and "zoe" is "Zoë"."""
    length = 0
    for position, character in enumerate(text):
        if length >= folded_length and _fold(character):
            return position
        length += len(_fold(character))
    return len(text)


def _remarked(inner: str, rest: str, typed: Typed) -> str:
    """A mark of ``inner``, followed in the text by the word characters
    ``rest``, marked as what was typed matched it."""
    token = inner + rest
    first = WORD.match(token)
    word = _fold(first.group()) if first else ""
    if word and _whole(word, typed):
        return f"{START}{token}{END}"
    prefix = max((p for p in typed.prefixes if word.startswith(p)), key=len, default="")
    if not prefix:
        return f"{START}{inner}{END}{rest}"
    cut = _length_on(token, len(prefix))
    return f"{START}{token[:cut]}{END}{token[cut:]}"


def narrow(marked: str, typed: Typed) -> str:
    """Words matched only by the typed prefix marked as far as the prefix
    goes, and words matched whole marked whole. Marks of phrases, and marks
    that start inside a word, stay as the engine made them."""
    if not typed.prefixes:
        return marked
    parts: list[str] = []
    position = 0
    while (start := marked.find(START, position)) != -1:
        end = marked.find(END, start)
        if end == -1:
            break
        inner = marked[start + 1 : end]
        tail = WORD.match(marked, end + 1)
        rest = tail.group() if tail else ""
        parts.append(marked[position:start])
        if any(c.isspace() for c in inner) or (
            start and _WORD_CHARACTER.fullmatch(marked[start - 1])
        ):
            parts.append(marked[start : end + 1])
            position = end + 1
        else:
            parts.append(_remarked(inner, rest, typed))
            position = end + 1 + len(rest)
    parts.append(marked[position:])
    return "".join(parts)


def fragments(marked: str, options: Snippets | None, typed: Typed) -> tuple[str, ...]:
    """A field's marked text as safe HTML: whole, or as snippets."""
    marked = narrow(marked, typed)
    parts = [marked] if options is None else snippet(marked, options)
    return tuple(render(part) for part in parts)
