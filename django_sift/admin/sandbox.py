"""The admin's "Try a search" sandbox."""

import json
import pprint
import time
from dataclasses import dataclass, field
from typing import Any

from django_sift.core.backends.handler import backends
from django_sift.core.exceptions import SiftError
from django_sift.core.fields import Field, ListField
from django_sift.core.index import Index
from django_sift.core.query.facets import TermsFacet
from django_sift.core.query.lookups import Q
from django_sift.core.query.nodes import Node
from django_sift.core.query.sorting import Sort, score
from django_sift.core.results import Results


def bounded_int(raw: str | None, *, default: int, lowest: int, highest: int) -> int:
    try:
        return min(max(int(raw or default), lowest), highest)
    except ValueError:
        return default


def _decode(field: Field[Any], raw: str) -> Any:
    element = field.inner if isinstance(field, ListField) else field
    return element.from_json(raw)


def parse_filters(index: type[Index], text: str) -> list[Node]:
    """Sandbox filters: one ``field__lookup=value`` per line, values typed per field.

    ``in`` takes comma-separated values, ``range`` two (``1,10``) and
    ``isnull`` true/false.
    """
    nodes = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        key, separator, raw = line.partition("=")
        if not separator:
            raise ValueError(f"Line {line_number}: expected field__lookup=value.")
        key, raw = key.strip(), raw.strip()
        name, _, lookup = key.partition("__")
        declared = index.get_field(name)
        if lookup == "isnull":
            value: Any = raw.lower() in ("1", "true", "yes")
        elif lookup in ("in", "range"):
            value = [_decode(declared, part.strip()) for part in raw.split(",")]
        else:
            value = _decode(declared, raw)
        nodes.append(Q(**{key: value}))
    return nodes


@dataclass
class Sandbox:
    """A search run from the admin, with everything needed to show it."""

    backend: str
    query: str = ""
    filters: str = ""
    facets: list[str] = field(default_factory=list)
    sort: str = ""
    size: int = 10
    results: Results[Any] | None = None
    error: str = ""
    milliseconds: float | None = None
    request: str = ""
    response: str = ""

    def run(self, index: type[Index]) -> None:
        try:
            search = index.search(self.query or None).using(self.backend)
            search = search.filter(*parse_filters(index, self.filters))
            search = search.facet(*(TermsFacet(name) for name in self.facets))
            if self.sort == "_score":
                search = search.order_by(score.desc())
            elif self.sort:
                search = search.order_by(
                    Sort(self.sort.lstrip("-"), descending=self.sort.startswith("-"))
                )
            search = search.page(1, size=self.size)
            backend = backends[self.backend]
            started = time.perf_counter()
            self.results = search.execute()
            self.milliseconds = (time.perf_counter() - started) * 1000
            build_request = getattr(backend, "request", None)
            if callable(build_request):
                self.request = json.dumps(
                    build_request(index, search.spec), indent=2, default=str
                )
            self.response = pprint.pformat(self.results.raw, width=100, compact=True)
        except (SiftError, ValueError, TypeError) as exc:
            self.error = f"{type(exc).__name__}: {exc}"
