"""FTS5 stores a second row of word forms for each field with a language.

The original row stays available for prefixes, spelling and typo distances.
Use a distinct field name so its vocabulary never includes the stems.
"""

import json
import re
from typing import Any

from python_sift.display import highlight
from python_sift.text.stemming import Stem
from python_sift.text.words import WORD_CHARACTER

# FTS5's unicode61 treats underscores as separators, unlike Python's \w.
_WORD = re.compile(rf"(?:(?!_){WORD_CHARACTER})+")
_MARKED_WORD = re.compile(rf"{highlight.START}?{_WORD.pattern}{highlight.END}?")


def field(name: str) -> str:
    return f"#stems:{name}"


def text(value: Any) -> str:
    if isinstance(value, list | tuple):
        return "\n".join(str(item) for item in value if item is not None)
    return "" if value is None else str(value)


def forms(content: str, stem: Stem) -> str:
    # One space-separated token per original word lets us map highlights
    # back to the original, including punctuation and case.
    return " ".join(stem(word.lower()) or word for word in _WORD.findall(content))


def restore(marked: str | None, original: str | None, value: str) -> str | None:
    if not marked:
        return original
    source = original or text(json.loads(value))
    forms = iter(marked.split())
    in_forms = in_original = False

    def replace(word: re.Match[str]) -> str:
        nonlocal in_forms, in_original
        token = next(forms, "")
        raw = word.group()
        # A phrase can span several words in either row. Only add marks
        # where the original doesn't already have them.
        matched = in_forms or highlight.START in token
        in_forms = matched and highlight.END not in token
        already = in_original or raw.startswith(highlight.START)
        in_original = already and not raw.endswith(highlight.END)
        if matched and not already:
            return f"{highlight.START}{raw}{highlight.END}"
        return raw

    return _MARKED_WORD.sub(replace, source)
