from dataclasses import dataclass
from enum import StrEnum


class Level(StrEnum):
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Issue:
    """A framework-neutral health finding; integrations map it to their own checks."""

    level: Level
    message: str
    hint: str = ""
    id: str = ""
