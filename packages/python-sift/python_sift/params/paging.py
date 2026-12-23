"""Parameters choosing which results come, in which order: a sort choice,
page numbers and cursors."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import InvalidCursor, ParamError
from python_sift.params.base import Param, QueryData, last_value
from python_sift.query import cursor as cursor_tokens
from python_sift.query import sorting

if TYPE_CHECKING:
    from python_sift.query.search import Search

MAX_RESULTS = 10_000


class Sort(Param[str]):
    """A choice of orders: ``{key: (label, sort or [sorts])}``; the first is the default."""

    def __init__(
        self,
        options: Mapping[str, tuple[str, sorting.Sort | Sequence[sorting.Sort]]],
        *,
        name: str = "",
        help: str = "",
    ) -> None:
        self.labels = {key: label for key, (label, _) in options.items()}
        self.options = {
            key: (sorts,) if isinstance(sorts, sorting.Sort) else tuple(sorts)
            for key, (_, sorts) in options.items()
        }
        self.name = name
        self.help = help or "The order of the results."

    def convert(self, raw: Any) -> str:
        if raw not in self.options:
            raise ParamError(
                "invalid_choice",
                "Select a valid choice. %(value)s is not one of the available choices.",
                {"value": raw},
            )
        return raw

    def apply(self, search: "Search[Any]", value: str | None) -> "Search[Any]":
        key = value or next(iter(self.options), None)
        return search.order_by(*self.options[key]) if key else search

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(self.name, {"type": "string", "enum": list(self.options)})
        ]


@dataclass(frozen=True)
class PageRequest:
    number: int
    size: int


class Page(Param[PageRequest]):
    """Page number (``page``) and optionally page size (``size_param``).

    Paging stops at ``max_results`` (page x size), so deep pages can't make
    the backend scan arbitrarily far; use ``Cursor`` for that.
    """

    def __init__(
        self,
        *,
        size: int = 20,
        max_size: int = 100,
        size_param: str | None = None,
        max_results: int = MAX_RESULTS,
        name: str = "",
    ) -> None:
        self.size = size
        self.max_size = max_size
        self.size_param = size_param
        self.max_results = max_results
        self.name = name

    def keys(self) -> list[str]:
        return [self.name, *([self.size_param] if self.size_param else [])]

    def raw(self, data: QueryData) -> tuple[str, str]:
        size = last_value(data.getlist(self.size_param)) if self.size_param else ""
        return last_value(data.getlist(self.name)), size

    def is_empty(self, raw: Any) -> bool:
        return False  # always a page, the first by default

    def convert(self, raw: Any) -> PageRequest:
        number_raw, size_raw = raw
        number = self._positive(number_raw or "1", "invalid_page", "Invalid page.")
        size = self.size
        if size_raw:
            size = min(
                self._positive(size_raw, "invalid_size", "Invalid page size."),
                self.max_size,
            )
        if (number - 1) * size >= self.max_results:
            raise ParamError(
                "too_deep",
                "Page %(page)d is beyond the first %(limit)d results.",
                {"page": number, "limit": self.max_results},
            )
        return PageRequest(number, size)

    @staticmethod
    def _positive(raw: str, code: str, message: str) -> int:
        if not raw.isdigit() or int(raw) < 1:
            raise ParamError(code, message)
        return int(raw)

    def apply(self, search: "Search[Any]", value: PageRequest | None) -> "Search[Any]":
        value = value or PageRequest(1, self.size)
        return search.page(value.number, size=value.size)

    def openapi(self) -> list[dict[str, Any]]:
        parameters = [
            self._parameter(
                self.name, {"type": "integer", "minimum": 1}, description="Page number."
            )
        ]
        if self.size_param:
            parameters.append(
                self._parameter(
                    self.size_param,
                    {"type": "integer", "minimum": 1, "maximum": self.max_size},
                    description="Results per page.",
                )
            )
        return parameters


class Cursor(Param[str]):
    """Keyset pagination: ``cursor`` is the previous page's ``next_cursor``.

    Cursors are checked when parsed: a malformed or forged one is an
    ``invalid_cursor`` error. One made for another sort is only found when
    the search is built (``ParamError``). Needs a signing secret
    (``python_sift.query.cursor.set_secret()``).

    ``snapshot=60`` pages over a point-in-time view kept open that many
    seconds between pages (``Search.snapshot()``). Outside Elasticsearch
    and OpenSearch this keeps hits in the backend instance (32 snapshots
    at most). Each first page can open one, so rate-limit the endpoint.
    """

    def __init__(
        self, *, size: int = 20, snapshot: int | None = None, name: str = ""
    ) -> None:
        self.size = size
        self.snapshot = snapshot
        self.name = name

    def convert(self, raw: Any) -> str:
        cursor_tokens.require_secret()
        token = str(raw)
        try:
            cursor_tokens.decode(token)
        except InvalidCursor as exc:
            raise ParamError("invalid_cursor", str(exc)) from exc
        return token

    def apply(self, search: "Search[Any]", value: str | None) -> "Search[Any]":
        cursor_tokens.require_secret()
        if self.snapshot is not None and not value:
            search = search.snapshot(keep_alive=self.snapshot)
        try:
            return search.page(1, size=self.size).after(value)
        except InvalidCursor as exc:
            raise ParamError("invalid_cursor", str(exc)) from exc

    def openapi(self) -> list[dict[str, Any]]:
        return [
            self._parameter(
                self.name,
                {"type": "string"},
                description="The cursor of the next page.",
            )
        ]
