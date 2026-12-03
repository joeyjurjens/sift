"""The admin's "Try a search" sandbox."""

import json
import pprint
import time
from dataclasses import dataclass
from typing import Any

from django.http import QueryDict

from django_sift.console.base import console_search
from django_sift.forms import SearchForm, searchform_factory
from sift.backends.handler import backends
from sift.exceptions import SiftError
from sift.fields import Field, ListField
from sift.index import Index
from sift.query.lookups import Q
from sift.query.nodes import Node
from sift.results import Results

FORM_PREFIX = "f"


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
    """A search run from the admin, with everything needed to show it.

    It searches through a form generated from the index (``searchform_factory``),
    so facets show their values and counts like on a real search page; the
    filter lines are an extra, for lookups the form doesn't offer.
    """

    index: type[Index]
    form: SearchForm
    backend: str
    filters: str = ""
    size: int = 10
    results: Results[Any] | None = None
    error: str = ""
    milliseconds: float | None = None
    request: str = ""
    response: str = ""
    rewritten: str = ""

    @classmethod
    def for_request(
        cls, index: type[Index], params: QueryDict | None, backend: str
    ) -> "Sandbox":
        form_class = searchform_factory(index)
        if params is None:
            return cls(index, form_class(prefix=FORM_PREFIX), backend)
        return cls(
            index,
            form_class(data=params, prefix=FORM_PREFIX),
            backend,
            filters=params.get("filters", ""),
            size=bounded_int(params.get("size"), default=10, lowest=1, highest=100),
        )

    def run(self) -> None:
        try:
            search = self.form.get_search(console_search(self.index)).using(
                self.backend
            )
            search = search.filter(*parse_filters(self.index, self.filters))
            search = search.page(1, size=self.size)
            backend = backends[self.backend]
            spec = search.rewritten()
            if spec != search.spec:
                self.rewritten = pprint.pformat(
                    {"query": spec.query, "filters": spec.filters}, width=100
                )
            started = time.perf_counter()
            self.results = search.cache(False).execute()
            self.milliseconds = (time.perf_counter() - started) * 1000
            self.form.update_from(self.results)
            build_request = getattr(backend, "request", None)
            if callable(build_request):
                self.request = json.dumps(
                    build_request(self.index, spec), indent=2, default=str
                )
            self.response = pprint.pformat(self.results.raw, width=100, compact=True)
        except (SiftError, ValueError, TypeError) as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def facet_fields(self) -> list[Any]:
        return self.form.facet_fields()

    def other_fields(self) -> list[Any]:
        names = {bound.name for bound in self.facet_fields()} | {"q", "sort"}
        return [self.form[name] for name in self.form.fields if name not in names]
