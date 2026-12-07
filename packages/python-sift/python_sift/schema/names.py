"""What names sift builds into field and index names may look like.

Engines differ in what they accept, so names stay within what all of
them do: field names (and the parts sift adds to them, such as a
dimension's keys in ``price_wholesale``) are lowercase ASCII, and index
names allow ``-`` too.
"""

import re
from dataclasses import dataclass

from python_sift.exceptions import ConfigurationError


@dataclass(frozen=True)
class NameRule:
    pattern: re.Pattern[str]
    explanation: str
    """Said in the error, e.g. "lowercase letters, digits and underscores"."""

    def check(self, value: str, what: str, *, owner: str = "") -> None:
        """Raises unless ``value`` fits; ``what`` says what it names, e.g.
        ``"field name"``, ``owner`` where it's declared."""
        if not self.pattern.fullmatch(value):
            prefix = f"{owner}: " if owner else ""
            raise ConfigurationError(
                f"{prefix}{value!r} isn't a valid {what}: {self.explanation}."
            )


FIELD_NAME = NameRule(
    re.compile(r"[a-z][a-z0-9_]{0,62}"),
    "lowercase letters, digits and underscores, starting with a letter",
)
"""Fields configuration adds."""

FIELD_NAME_PART = NameRule(
    re.compile(r"[a-z0-9_]+"),
    "it becomes part of field names, so lowercase letters, digits and underscores",
)
"""Dimensions and their keys (``price_<key>``)."""

INDEX_NAME_PART = NameRule(
    re.compile(r"[A-Za-z0-9_-]+"),
    "it becomes part of an index's name, so letters, digits, '-' and '_'",
)
"""Partitions (``<index>__<partition>``)."""
