"""Words as sift itself reads them, where it works on text without an
engine: synonyms, stopwords, spelling, the search syntax, curations, "more
like this". Engines analyse text their own way; this only has to agree
with itself.
"""

import re

WORD = re.compile(r"\w+")
"""A word: letters, digits and underscores, in any script. For splitting
text where the words keep their case (``WORD.findall``) or are replaced in
place (``WORD.sub``)."""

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
