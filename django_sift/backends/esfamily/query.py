"""Query nodes for Elasticsearch-family features the common API doesn't cover.

They mix with the common API in the same expression tree, compile only on
Elasticsearch/OpenSearch, and raise ``UnsupportedFeature`` elsewhere::

    from django_sift.backends.esfamily import query as es

    ArticleIndex.search(
        es.FunctionScore(
            sift.Match("climate"),
            functions=(es.decay(ArticleIndex.published_at, origin="now", scale="30d"),),
        )
    ).filter(ArticleIndex.category == "news")

``FunctionScore``, ``RawQuery``, ``decay`` and ``field_value_factor`` work on
both engines; ``Pinned`` is Elasticsearch-only (OpenSearch has no pinned query).
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal

from django_sift.backends.esfamily.base import FilterCompiler, Json, TextCompiler
from django_sift.core.fields import Field
from django_sift.core.query.nodes import Node

type DecayFunction = Literal["gauss", "exp", "linear"]
type ScoreMode = Literal["multiply", "sum", "avg", "first", "max", "min"]
type BoostMode = Literal["multiply", "replace", "sum", "avg", "max", "min"]
type Modifier = Literal[
    "none",
    "log",
    "log1p",
    "log2p",
    "ln",
    "ln1p",
    "ln2p",
    "square",
    "sqrt",
    "reciprocal",
]


@dataclass(frozen=True)
class RawQuery(Node):
    """Any query JSON, verbatim. Works in ``search()`` (scored) and ``filter()``."""

    family = "esfamily"
    query: Json


@dataclass(frozen=True)
class FunctionScore(Node):
    """Re-score ``query`` with score functions (see ``decay``, ``field_value_factor``)."""

    family = "esfamily"
    query: Node | None
    functions: tuple[Json, ...]
    score_mode: ScoreMode = "multiply"
    boost_mode: BoostMode = "multiply"

    def walk(self) -> Iterator[Node]:
        yield self
        if self.query is not None:
            yield from self.query.walk()


@dataclass(frozen=True)
class Pinned(Node):
    """Put ``ids`` first, in that order, above the hits of ``query``."""

    family = "elasticsearch"
    ids: tuple[str, ...]
    query: Node

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.query.walk()


def decay[V](
    field: Field[V],
    *,
    origin: V | str,
    scale: str | float,
    offset: str | float | None = None,
    decay: float = 0.5,
    function: DecayFunction = "gauss",
    weight: float | None = None,
) -> Json:
    """A decay function: scores fall off with distance from ``origin``.

    ``origin`` is a value of the field's type or an engine expression such
    as ``"now"``; ``scale``/``offset`` take engine units (``"30d"``,
    ``"10km"``) or numbers.
    """
    settings: Json = {
        "origin": origin if isinstance(origin, str) else field.to_json(origin),
        "scale": scale,
        "decay": decay,
    }
    if offset is not None:
        settings["offset"] = offset
    result: Json = {function: {field.name: settings}}
    if weight is not None:
        result["weight"] = weight
    return result


def field_value_factor(
    field: Field[Any],
    *,
    factor: float = 1.0,
    modifier: Modifier = "none",
    missing: float | None = None,
) -> Json:
    """Scale scores by a numeric field, e.g. popularity or rating."""
    settings: Json = {"field": field.name, "factor": factor, "modifier": modifier}
    if missing is not None:
        settings["missing"] = missing
    return {"field_value_factor": settings}


@TextCompiler.register(RawQuery)
@FilterCompiler.register(RawQuery)
def _raw(compiler: Any, node: RawQuery) -> Json:
    return node.query


@TextCompiler.register(FunctionScore)
def _function_score(compiler: TextCompiler, node: FunctionScore) -> Json:
    query = (
        compiler.compile(node.query) if node.query is not None else {"match_all": {}}
    )
    return {
        "function_score": {
            "query": query,
            "functions": list(node.functions),
            "score_mode": node.score_mode,
            "boost_mode": node.boost_mode,
        }
    }


@TextCompiler.register(Pinned)
def _pinned(compiler: TextCompiler, node: Pinned) -> Json:
    return {"pinned": {"ids": list(node.ids), "organic": compiler.compile(node.query)}}
