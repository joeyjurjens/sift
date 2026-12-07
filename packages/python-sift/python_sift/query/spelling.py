"""Spelling suggestions ("did you mean"): the closest indexed word per typed word.

Backends supply candidate words with how many documents contain them; the
choice is made here, the same way everywhere: the smallest edit distance
(at most 1 for words up to 4 letters, else 2), then the most documents, then
alphabetical. A word that is itself indexed is kept as typed.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from python_sift.text.words import WORD, words

MAX_WORDS = 10


def typed_words(text: str) -> list[str]:
    """The words to correct: the first ``MAX_WORDS`` of ``text``."""
    return list(words(text)[:MAX_WORDS])


def max_distance(word: str) -> int:
    return 1 if len(word) <= 4 else 2


def distance(a: str, b: str, limit: int = 2) -> int:
    """Damerau-Levenshtein (optimal string alignment) distance, capped at ``limit + 1``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous2: list[int] = []
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            current[j] = min(
                previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost
            )
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                current[j] = min(current[j], previous2[j - 2] + 1)
        if min(current) > limit:
            return limit + 1
        previous2, previous = previous, current
    return previous[-1]


def closest(word: str, candidates: Mapping[str, int]) -> str | None:
    """The best replacement for ``word`` among ``{candidate: documents}``."""
    if candidates.get(word):
        return None
    limit = max_distance(word)
    scored = [
        (d, -count, candidate)
        for candidate, count in candidates.items()
        if count and (d := distance(word, candidate, limit)) <= limit
    ]
    return min(scored)[2] if scored else None


@dataclass(frozen=True)
class Suggestion:
    """A corrected query, and which words changed."""

    text: str
    corrections: Mapping[str, str]

    def __str__(self) -> str:
        return self.text


def correct(text: str, replacements: Mapping[str, str]) -> Suggestion | None:
    """``text`` with ``replacements`` applied word by word, or None if none apply."""
    if not replacements:
        return None
    corrected = WORD.sub(
        lambda match: replacements.get(match.group().lower(), match.group()), text
    )
    return Suggestion(corrected, dict(replacements))
