"""SQL fragments shared by the database backends."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Sql:
    """A SQL fragment with its parameters, so values never touch the text."""

    text: str
    params: tuple[Any, ...] = ()


TRUE = Sql("1 = 1")
FALSE = Sql("1 = 0")


def join(parts: Sequence[Sql], separator: str, *, group: bool = True) -> Sql:
    """Join fragments; ``group`` parenthesizes each one (for boolean logic)."""
    return Sql(
        separator.join(f"({part.text})" if group else part.text for part in parts),
        tuple(param for part in parts for param in part.params),
    )
