"""Which typos a search that forgives them (``Fuzzy``) lets through.

Each engine has its own rules for how long a word must be before a typo
is forgiven: Elasticsearch 3 and 6 letters for one and two, Meilisearch 5
and 9, Typesense 4 and 7. ``Typos`` states them once, for every engine:

    class ProductIndex(Index):
        title = TextField()

        class Meta:
            name = "products"
            typos = Typos(one_from=5, two_from=None, exact={"ikea"})

    ProductIndex.search(Fuzzy("lmap"))                     # the index's rules
    ProductIndex.search(Fuzzy("lmap", typos=Typos(one_from=3)))  # this search's

Without rules, each engine keeps its own. Meilisearch keeps typo rules
per index, so there a search can't ask for others (``UnsupportedFeature``),
and they apply to every search of the index, as Meilisearch forgives typos
in all of them. Typesense can't keep chosen words exact.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from python_sift.text.words import words

if TYPE_CHECKING:
    from python_sift.query.nodes import Fuzzy
    from python_sift.schema.index import Index


@dataclass(frozen=True, init=False)
class Typos:
    one_from: int = 4
    """Letters a word needs before one typo is forgiven."""
    two_from: int | None = 8
    """Letters it needs before two are; ``None`` never forgives two."""
    numbers: bool = False
    """Whether words with digits in them ("v8", "2024") may have typos:
    off, as a typo there is usually another model or year."""
    exact: frozenset[str] = field(default_factory=frozenset)
    """Words that are never read as a typo of another, such as brand names
    close to common words."""

    def __init__(
        self,
        one_from: int = 4,
        two_from: int | None = 8,
        *,
        numbers: bool = False,
        exact: Iterable[str] = (),
    ) -> None:
        if one_from < 1:
            raise ValueError("A word needs at least one letter for a typo.")
        if two_from is not None and two_from <= one_from:
            raise ValueError("two_from is more letters than one_from.")
        object.__setattr__(self, "one_from", one_from)
        object.__setattr__(self, "two_from", two_from)
        object.__setattr__(self, "numbers", numbers)
        object.__setattr__(
            self, "exact", frozenset(word.casefold() for word in exact if word)
        )

    def edits(self, word: str) -> int:
        """How many typos ``word`` may have."""
        if word.casefold() in self.exact:
            return 0
        if not self.numbers and any(char.isdigit() for char in word):
            return 0
        if self.two_from is not None and len(word) >= self.two_from:
            return 2
        return 1 if len(word) >= self.one_from else 0

    def per_word(self, text: str) -> list[tuple[str, int]]:
        """``text``'s words, each with the typos it may have."""
        return [(word, self.edits(word)) for word in words(text)]


AUTO = Typos(one_from=3, two_from=6, numbers=True)
"""Elasticsearch's AUTO, for engines without typo rules of their own."""


def for_index(index: type["Index"]) -> Typos | None:
    """``index``'s typo rules: configured outside the code, else its
    ``Meta.typos``; ``None`` leaves each engine its own."""
    from python_sift import configuration

    settings = configuration.settings_for(index)
    if settings is not None and settings.typos is not None:
        return settings.typos
    return index._meta.typos


def for_search(index: type["Index"], node: "Fuzzy") -> Typos | None:
    """The rules a ``Fuzzy`` search follows: its own, else its index's."""
    return node.typos if node.typos is not None else for_index(index)
