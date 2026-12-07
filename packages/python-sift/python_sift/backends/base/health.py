from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit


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


def unreachable(engine: str, error: Exception) -> Issue:
    """What every backend reports when its engine doesn't answer; ``engine``
    says which, e.g. "Solr at http://search:8983"."""
    return Issue(Level.WARNING, f"{engine} is unreachable: {error}", id="sift.W010")


def without_credentials(url: str) -> str:
    """``url`` without a user and password, for messages."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()
