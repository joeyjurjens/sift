"""Search syntax people type: ``climate "carbon tax" -opinion``, ``cabin or cottage``.

- words must all match;
- ``"quoted words"`` must appear as a phrase;
- ``-word`` and ``-"a phrase"`` must not appear;
- ``or`` between two items matches either: ``cabin or cottage forest`` is
  (cabin OR cottage) AND forest.

Anything else is taken as plain words, so input can't break a search. The
result is a tree of ``Match``/``Phrase`` nodes for backends that combine text
queries; Meilisearch and Typesense, which take one query string, get the
syntax they understand themselves (``Feature.TEXT_USER_SYNTAX``).
"""

import re
from dataclasses import dataclass, field

from python_sift.query.nodes import (
    And,
    FieldBoost,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
)
from python_sift.text.words import WORD

_TOKEN = re.compile(r'(-?)"([^"]*)"?|(-?)([^\s"]+)')
MAX_ITEMS = 20


@dataclass(frozen=True)
class Item:
    words: tuple[str, ...]
    phrase: bool = False
    excluded: bool = False


@dataclass(frozen=True)
class Parsed:
    groups: tuple[tuple[Item, ...], ...] = ()
    """Required groups; the items in a group are alternatives (``or``)."""
    excluded: tuple[Item, ...] = field(default=())

    @property
    def has_or(self) -> bool:
        return any(len(group) > 1 for group in self.groups)


def parse(text: str) -> Parsed:
    items: list[Item | str] = []
    for match in _TOKEN.finditer(text):
        minus_quoted, quoted, minus, bare = match.groups()
        if quoted is not None:
            words = tuple(WORD.findall(quoted))
            if words:
                items.append(
                    Item(words, phrase=len(words) > 1, excluded=bool(minus_quoted))
                )
            continue
        if bare.lower() == "or" and not minus:
            items.append("or")
            continue
        words = tuple(WORD.findall(bare))
        if words:
            items.append(Item(words, phrase=len(words) > 1, excluded=bool(minus)))
    groups: list[list[Item]] = []
    excluded: list[Item] = []
    pending_or = False
    for item in items[: MAX_ITEMS * 2]:
        if item == "or":
            pending_or = bool(groups)
            continue
        assert isinstance(item, Item)
        if item.excluded:
            excluded.append(item)
        elif pending_or:
            groups[-1].append(item)
        else:
            groups.append([item])
        pending_or = False
    return Parsed(
        tuple(tuple(group) for group in groups[:MAX_ITEMS]), tuple(excluded[:MAX_ITEMS])
    )


def to_node(parsed: Parsed, fields: tuple[FieldBoost, ...] = ()) -> Node | None:
    """The syntax as a query tree, for backends that combine text queries."""

    def node(item: Item) -> Node:
        text = " ".join(item.words)
        if item.phrase:
            return Phrase(text, fields=fields)
        return Match(text, fields=fields, operator=Operator.AND)

    required: list[Node] = []
    for group in parsed.groups:
        alternatives = [node(item) for item in group]
        required.append(
            alternatives[0] if len(alternatives) == 1 else Or(tuple(alternatives))
        )
    required += [Not(node(item)) for item in parsed.excluded]
    if not required:
        return None
    return required[0] if len(required) == 1 else And(tuple(required))


def to_string(parsed: Parsed) -> str:
    """The syntax as one query string, as Meilisearch and Typesense read it."""
    parts = []
    for group in parsed.groups:
        for item in group:
            text = " ".join(item.words)
            parts.append(f'"{text}"' if item.phrase else text)
    for item in parsed.excluded:
        text = " ".join(item.words)
        parts.append(f'-"{text}"' if item.phrase else f"-{text}")
    return " ".join(parts)
