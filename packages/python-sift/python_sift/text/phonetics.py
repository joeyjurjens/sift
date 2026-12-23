"""Phonetic keys: words as they sound, so that spellings that sound alike
("Smith" and "Smyth", "Catherine" and "Kathryn") share a key.

The keys follow Metaphone, which reads words the way English does, with a
few rules of its own for names. sift makes them in Python for documents
and searches alike, so every engine compares the same keys; engines' own
phonetic filters differ from each other, and most have none.

Words Metaphone can't read (other scripts, codes with digits) match as
they are spelled. Their key starts with a letter no other key starts with,
so the word "0" isn't "Thai", also on engines that ignore case.
"""

import re
import unicodedata

from python_sift.text.normalizers import STEPS
from python_sift.text.words import WORD

_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'"})
_LETTER_ENDING = re.compile(r"'\w\b")
"""The "'s" of "John's", which is no word of its own."""
_LETTERS = str.maketrans(
    {"æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
)
"""Latin letters Unicode doesn't take apart into a letter and an accent."""

_AS_SPELLED = "z"
"""Starts the key of a word that can't be read. No sound is written with a z."""
_LOOKAHEAD = 4
"""The letters after one that its sound can depend on: "ned" at the end of
a word, and whether the word ends there."""

_VOWELS = frozenset("aeiou")
_VOICED = _VOWELS | {"y"}
"""What sounds a letter that is silent before a consonant."""
_FRONT = frozenset("eiy")
"""The vowels that soften a c, d or g before them."""
_SILENT_STARTS = ("ae", "gn", "kn", "pn", "ps", "wr")
_SILENT_H_AFTER = frozenset("cgpst")
_SAME = {
    "f": "F",
    "j": "J",
    "l": "L",
    "m": "M",
    "n": "N",
    "q": "K",
    "r": "R",
    "v": "F",
    "x": "KS",
    "z": "S",
}
"""Letters that sound the same wherever they are."""


def phonetic_keys(text: str, *, parts: bool = False) -> tuple[str, ...]:
    """The key of each word of ``text``, in order, each key once.

    An apostrophe joins: "O'Brien" is also written "Obrien". For stored
    text, ``parts`` adds the words on either side of it, so that "Brien"
    and "O Brien" find it too.
    """
    text = text.translate(_APOSTROPHES)
    found = WORD.findall(text.replace("'", ""))
    if parts and "'" in text:
        found += WORD.findall(_LETTER_ENDING.sub("", text))
    # An emoji's variation selector is a combining mark, a word of its own.
    said = (word for word in found if any(map(str.isalnum, word)))
    return tuple(dict.fromkeys(map(phonetic_key, said)))


def phonetic_key(word: str) -> str:
    """How ``word`` sounds, in capitals (``0`` is "th"), or the word itself
    in lowercase after a ``z`` when it can't be read."""
    lowered = word.casefold()
    folded = STEPS["asciifolding"](lowered.translate(_LETTERS))
    if not folded.isascii():
        # Accents are part of the letter in scripts such as Devanagari.
        return _AS_SPELLED + unicodedata.normalize("NFKC", lowered)
    sounds = _metaphone(folded) if folded.isalpha() else ""
    return sounds or _AS_SPELLED + folded


def _simplified(word: str) -> str:
    """``word`` without what its first letters leave silent."""
    if word.startswith(_SILENT_STARTS):
        return word[1:]
    if word.startswith(("rh", "wh")):
        return word[0] + word[2:]
    if word.startswith(("thom", "tham")):
        return "t" + word[2:]
    if word.startswith("x"):
        return "s" + word[1:]
    if word.startswith("y") and word[1:2] not in _VOWELS:
        return "i" + word[1:]
    return word


def _metaphone(word: str) -> str:
    word = _simplified(word)
    return "".join(_sound(word, i) for i in range(len(word)))


def _sound(word: str, i: int) -> str:
    """What the letter at ``i`` adds to the key: nothing for a silent one."""
    letter = word[i]
    before = word[i - 1] if i else ""
    rest = word[i + 1 : i + 1 + _LOOKAHEAD]
    after = rest[:1]
    if letter == before and letter != "c":
        return ""
    if letter in _SAME:
        return _SAME[letter]
    if letter in _VOWELS:
        return "" if i else letter.upper()
    match letter:
        case "b":
            return "" if before == "m" and not rest else "B"
        case "c":
            return _c(before, rest, first=i == 0)
        case "d":
            if rest.startswith(("ge", "gi", "gy")):
                return "J"
            return "" if after == "t" else "T"
        case "g":
            return _g(before, rest)
        case "h":
            return "H" if after in _VOICED and before not in _SILENT_H_AFTER else ""
        case "k":
            return "" if before == "c" else "K"
        case "p":
            return "F" if after == "h" else "P"
        case "s":
            if rest.startswith("ch") and i == 0 and rest[2:3] not in _VOICED:
                return "X"  # Schmidt, Schneider
            return "X" if rest.startswith(("h", "io", "ia")) else "S"
        case "t":
            if rest.startswith(("ia", "io")):
                return "X"
            if after == "h":
                return "0"
            return "" if rest.startswith("ch") else "T"
        case "w":
            return "W" if after in _VOICED else ""
        case _:  # y
            return "" if i else "Y"


def _c(before: str, rest: str, *, first: bool) -> str:
    if rest.startswith("h"):
        if before == "s":
            # The s of "Schmidt" has the whole sound; "school" has a k.
            return "K" if rest[1:2] in _VOICED else ""
        if before == "c":
            return ""
        return "K" if first and rest[1:2] not in _VOICED else "X"
    if rest.startswith("ia"):
        return "X"
    if rest[:1] in _FRONT:
        return "" if before == "s" else "S"
    return "" if before == "c" else "K"


def _g(before: str, rest: str) -> str:
    if rest.startswith("g"):
        return "K"
    if rest.startswith("h"):
        return "K" if rest[1:2] in _VOICED else ""
    if rest in ("n", "ned"):
        return ""
    if rest[:1] in _FRONT:
        return "" if before == "d" else "J"
    return "K"
