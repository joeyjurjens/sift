"""Words as sift itself reads them, where it works on text without an
engine: synonyms, stopwords, spelling, the search syntax, curations, "more
like this". Engines analyse text their own way; this only has to agree
with itself.
"""

import re
import unicodedata
from itertools import chain


def _marks() -> str:
    """Unicode's combining marks (categories Mn, Mc, Me) as character class
    ranges. ``\\w`` leaves them out, which would split "हिन्दी" at its vowel
    signs and "café" written with a combining accent. Marks only exist in
    planes 0, 1 and 14 (the rest are ideographs, private use or unassigned),
    so only those are read: a tenth of the time of reading every plane."""
    planes = chain(range(0x20000), range(0xE0000, 0xF0000))
    marks = [c for c in planes if unicodedata.category(chr(c)).startswith("M")]
    ranges: list[tuple[int, int]] = []
    for code in marks:
        if ranges and ranges[-1][1] == code - 1:
            ranges[-1] = (ranges[-1][0], code)
        else:
            ranges.append((code, code))
    return "".join(
        re.escape(chr(first)) + ("-" + re.escape(chr(last)) if last > first else "")
        for first, last in ranges
    )


WORD_CHARACTER = rf"[\w{_marks()}]"
"""One character of a word, for patterns built around words (``(?<!...)``)."""

WORD = re.compile(WORD_CHARACTER + "+")
"""A word: letters, digits, underscores and combining marks, in any script.
For splitting text where the words keep their case (``WORD.findall``) or are
replaced in place (``WORD.sub``)."""

COMMON = frozenset(
    "the and for with that this from are was were has have had not but you your "
    "our their they them his her its will can all any into about over more than "
    "een het van voor met dat die zijn niet aan ook als bij der und die das mit".split()
)
"""A small, language-neutral-ish list of words too common to tell texts
apart, for "more like this"; admin or code stopwords add to it."""


def words(text: str) -> tuple[str, ...]:
    """The words of ``text``, lowercased, for comparing what was typed."""
    # Split first: lowercasing can add combining marks (İ to i̇) that
    # would split a word.
    return tuple(word.lower() for word in WORD.findall(text))
