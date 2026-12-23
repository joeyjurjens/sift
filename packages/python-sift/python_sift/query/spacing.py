"""Try one changed word boundary, leaving other word requirements intact."""

from collections.abc import Iterator
from dataclasses import replace
from itertools import islice, zip_longest

from python_sift.query.nodes import And, Match, Node, Operator, Or, Phrase
from python_sift.text.words import WORD


def _joins(node: Match) -> Iterator[Node]:
    words = WORD.findall(node.text)
    needed = node.words_needed(len(words))
    for i in range(len(words) - 1):
        joined = words[i] + words[i + 1]
        rest = words[:i] + words[i + 2 :]
        term = Match(
            joined, node.fields, prefix_last=node.prefix_last and i + 2 == len(words)
        )
        yield _with_rest(node, term, rest, needed - 2, i + 2 == len(words))


def _splits(node: Match) -> Iterator[Node]:
    words = WORD.findall(node.text)
    needed = node.words_needed(len(words))
    cuts = []
    for i, word in enumerate(words):
        if not word.isalpha() or len(word) > 24:
            continue
        # Try central breaks first so a long word doesn't spend the query
        # budget on increasingly unlikely short prefixes.
        cuts.append(
            [
                (i, n)
                for n in sorted(
                    range(2, len(word) - 1), key=lambda n: abs(len(word) - 2 * n)
                )
            ]
        )
    for turn in zip_longest(*cuts):
        for item in turn:
            if item is None:
                continue
            i, cut = item
            word = words[i]
            rest = words[:i] + words[i + 1 :]
            split = Phrase(f"{word[:cut]} {word[cut:]}", node.fields)
            yield _with_rest(node, split, rest, needed - 1, i + 1 == len(words))


def _with_rest(
    node: Match, term: Node, rest: list[str], needed: int, last: bool
) -> Node:
    if needed <= 0:
        return term
    other = Match(
        " ".join(rest),
        node.fields,
        operator=Operator.AND if needed == len(rest) else Operator.OR,
        at_least=needed if needed < len(rest) else None,
        prefix_last=node.prefix_last and not last,
    )
    return And((term, other))


def expand(node: Node) -> Node:
    if not isinstance(node, Match) or not node.split_join:
        return node
    original = replace(node, split_join=False)
    # Each branch becomes a separate full-text expression (and potentially
    # several SQLite joins). Never enumerate combinations of changes.
    alternatives = (
        variant
        for pair in zip_longest(_joins(original), _splits(original))
        for variant in pair
        if variant is not None
    )
    variants = tuple(dict.fromkeys(islice(alternatives, 12)))
    return Or((original, *variants)) if variants else original
