"""What every parameter shares: reading request data, and the ``Param`` base."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from python_sift.query.search import Search


class QueryData(Protocol):
    """A multi-valued mapping: Django's ``QueryDict``, Werkzeug's ``MultiDict``,
    Starlette's ``QueryParams``."""

    def getlist(self, key: str) -> list[str]: ...


class _Plain:
    """A plain dict as ``QueryData``: values are strings or lists of strings."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.data = data

    def getlist(self, key: str) -> list[str]:
        value = self.data.get(key)
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]


def as_query_data(data: QueryData | Mapping[str, Any] | None) -> QueryData:
    if data is None:
        return _Plain({})
    if isinstance(data, Mapping) and not callable(getattr(data, "getlist", None)):
        return _Plain(data)
    return cast(QueryData, data)


def last_value(values: list[str]) -> str:
    """The last value wins for single-valued parameters, as in most frameworks."""
    return values[-1].strip() if values else ""


class Param[V]:
    """One parameter (or a group, like a range's min and max) of a search.

    Subclasses convert raw strings (``convert``), apply the value to a search
    (``apply``) and describe their query keys for OpenAPI (``openapi``).
    ``parse`` reads the raw strings from request data.
    """

    name: str = ""
    help: str = ""

    def __set_name__(self, owner: type, name: str) -> None:
        if not self.name:
            self.name = name

    def keys(self) -> list[str]:
        """The query string keys this parameter reads."""
        return [self.name]

    def raw(self, data: QueryData) -> Any:
        return last_value(data.getlist(self.name))

    def is_empty(self, raw: Any) -> bool:
        return raw in ("", None, [], ())

    def parse(self, data: QueryData) -> V | None:
        raw = self.raw(data)
        return None if self.is_empty(raw) else self.convert(raw)

    def convert(self, raw: Any) -> V:
        """``raw`` (strings from the request) as a value; raises ``ParamError``."""
        raise NotImplementedError

    def apply(self, search: "Search[Any]", value: V | None) -> "Search[Any]":
        return search

    def openapi(self) -> list[dict[str, Any]]:
        return [self._parameter(self.name, {"type": "string"})]

    def _parameter(
        self, name: str, schema: dict[str, Any], **extra: Any
    ) -> dict[str, Any]:
        return {
            "name": name,
            "in": "query",
            "required": False,
            "description": self.help or name.replace("_", " "),
            "schema": schema,
            **extra,
        }
