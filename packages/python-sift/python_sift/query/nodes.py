"""The engine-neutral query AST.

Every way of expressing a query (typed field expressions, ``Q(**lookups)``,
backend-specific helpers) produces these nodes; backends only ever compile
nodes. Backend-specific nodes set ``family`` and are rejected by every other
backend during validation.
"""

import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, fields, is_dataclass, replace
from enum import StrEnum
from typing import Any, ClassVar

from python_sift.backends.base.features import Feature
from python_sift.exceptions import FieldError
from python_sift.query.typos import Typos


class Node:
    requires: ClassVar[Feature | None] = None
    family: ClassVar[str | None] = None

    def features(self) -> tuple[Feature, ...]:
        """What a backend needs to run this node: ``requires``, plus what
        its options ask for (``Match(at_least=...)``)."""
        return (self.requires,) if self.requires is not None else ()

    def __and__(self, other: "Node") -> "And":
        left = self.children if isinstance(self, And) else (self,)
        right = other.children if isinstance(other, And) else (other,)
        return And(left + right)

    def __or__(self, other: "Node") -> "Or":
        left = self.children if isinstance(self, Or) else (self,)
        right = other.children if isinstance(other, Or) else (other,)
        return Or(left + right)

    def __invert__(self) -> "Node":
        return self.child if isinstance(self, Not) else Not(self)

    def walk(self) -> Iterator["Node"]:
        yield self


@dataclass(frozen=True)
class And(Node):
    children: tuple[Node, ...]

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Or(Node):
    children: tuple[Node, ...]

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Not(Node):
    child: Node

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.child.walk()


@dataclass(frozen=True)
class Within(Node):
    """``child`` matched by one element of the nested field ``path``."""

    requires = Feature.FILTER_NESTED
    path: str
    child: Node

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.child.walk()


class Comparison(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"


class Operator(StrEnum):
    """How the terms of a text query combine."""

    OR = "or"
    AND = "and"


@dataclass(frozen=True)
class FieldBoost:
    """A field to search in, with its relative importance."""

    field: str
    boost: float = 1.0


@dataclass(frozen=True)
class FieldNode(Node):
    """A filter on a single index field, referenced by name so it serializes."""

    field: str


@dataclass(frozen=True)
class Compare(FieldNode):
    op: Comparison
    value: Any


@dataclass(frozen=True)
class AnyOf(FieldNode):
    values: tuple[Any, ...]


@dataclass(frozen=True)
class Range(FieldNode):
    gte: Any = None
    lte: Any = None
    lt: Any = None

    def __post_init__(self) -> None:
        if self.lte is not None and self.lt is not None:
            raise ValueError("A range can have only one upper bound.")

    def for_type(self, kind: str) -> "Range":
        if kind != "integer":
            return self
        # Integer serialization truncates towards zero. Preserve the set of
        # whole numbers instead: [1.5, 3.5) and [1.5, 3.5] both contain 2, 3.
        return replace(
            self,
            gte=_whole(self.gte),
            lt=_whole(self.lt),
            lte=_whole(self.lte, inclusive_end=True),
        )


def _whole(value: Any, *, inclusive_end: bool = False) -> Any:
    if value is None or isinstance(value, int | str):
        return value
    return math.floor(value) if inclusive_end else math.ceil(value)


@dataclass(frozen=True)
class Exists(FieldNode):
    pass


@dataclass(frozen=True)
class StartsWith(FieldNode):
    requires = Feature.FILTER_STARTSWITH
    value: str


@dataclass(frozen=True)
class GeoDistance(FieldNode):
    requires = Feature.FILTER_GEO
    lat: float
    lon: float
    km: float


@dataclass(frozen=True)
class GeoBox(FieldNode):
    """Points inside a box (a map view): ``top``/``bottom`` latitudes,
    ``left``/``right`` longitudes. ``left`` > ``right`` crosses the 180th
    meridian."""

    requires = Feature.FILTER_GEO
    top: float
    left: float
    bottom: float
    right: float


@dataclass(frozen=True)
class GeoPolygon(FieldNode):
    """Points inside a polygon: ``points`` are ``(lat, lon)`` corners in
    order, the ring not closed (the last corner joins the first)."""

    requires = Feature.FILTER_GEO_POLYGON
    points: tuple[tuple[float, float], ...]

    def edges(self) -> Iterator[tuple[tuple[float, float], tuple[float, float]]]:
        for position, start in enumerate(self.points):
            yield start, self.points[(position + 1) % len(self.points)]

    def contains(self, lat: float, lon: float) -> bool:
        """Ray casting: a point is inside if a ray from it crosses an odd
        number of edges. Used by backends that compute geo themselves."""
        inside = False
        for (lat1, lon1), (lat2, lon2) in self.edges():
            if (lat1 > lat) != (lat2 > lat):
                crossing = (lon2 - lon1) * (lat - lat1) / (lat2 - lat1) + lon1
                if lon < crossing:
                    inside = not inside
        return inside


@dataclass(frozen=True)
class TextNode(Node):
    """Free-text matching. Empty ``fields`` means the index's searchable fields."""

    text: str
    fields: tuple[FieldBoost, ...] = ()


@dataclass(frozen=True)
class Match(TextNode):
    """Words, each analysed as the field is (stemmed, folded).

    ``prefix_last=True`` also matches the last word as the start of a word,
    for text that is still being typed: "trai" finds "train" and "trail".
    The other words match as usual, and a whole-word match ranks above a
    match on the prefix alone.
    """

    requires = Feature.TEXT_MATCH
    operator: Operator = Operator.OR
    prefix_last: bool = False
    at_least: int | float | None = None
    """With ``Operator.OR``, how many of the words a result must contain:
    a count (``2``), a share of them (``0.75``, rounded down), or all but
    some (``-1``). Never fewer than one, nor more than there are words."""
    relax: bool = False
    """When nothing has all the words (or ``at_least`` of them), drop words
    from the end until something does: "blue linen shirt xl" still finds
    the blue linen shirts. Meilisearch and Typesense do this themselves
    for ``Operator.AND``; elsewhere sift searches again with fewer words."""
    split_join: bool = False
    """Also try a missing or extra space, as in "icecream" and "ice cream"."""

    def __post_init__(self) -> None:
        if self.at_least is None:
            return
        if self.operator is Operator.AND:
            raise ValueError("at_least= goes with Operator.OR; AND needs every word.")
        if isinstance(self.at_least, float) and not 0 < self.at_least < 1:
            raise ValueError("A share of the words is between 0 and 1, e.g. 0.75.")
        if self.at_least == 0:
            raise ValueError("at_least=0 would match everything; leave it out.")

    def features(self) -> tuple[Feature, ...]:
        extra = (Feature.TEXT_MINIMUM_MATCH,) if self.at_least is not None else ()
        return (*super().features(), *extra)

    def words_needed(self, words: int) -> int:
        """How many of ``words`` typed words a result must contain."""
        if self.operator is Operator.AND:
            return words
        if self.at_least is None:
            return min(1, words)
        if isinstance(self.at_least, float):
            needed = int(words * self.at_least)
        elif self.at_least < 0:
            needed = words + self.at_least
        else:
            needed = self.at_least
        return max(1, min(words, needed))

    @property
    def strict(self) -> bool:
        """Whether a result needs more than one of the words, so dropping
        words (``relax``) can find more."""
        return self.operator is Operator.AND or self.at_least is not None


@dataclass(frozen=True)
class Phrase(TextNode):
    requires = Feature.TEXT_PHRASE


@dataclass(frozen=True)
class Fuzzy(TextNode):
    """Words, forgiving typos: "lmap" finds "lamp". ``typos`` says which
    (``python_sift.query.typos``); without them the index's rules apply,
    else the engine's own."""

    requires = Feature.TEXT_FUZZY
    typos: Typos | None = None

    def features(self) -> tuple[Feature, ...]:
        if self.typos is None:
            return super().features()
        extra = (Feature.TEXT_TYPO_PER_SEARCH,)
        if self.typos.exact:
            extra += (Feature.TEXT_TYPO_EXACT_WORDS,)
        return (*super().features(), *extra)


@dataclass(frozen=True)
class Autocomplete(TextNode):
    """Search-as-you-type: every word must match, the last one as a prefix.

    Without ``fields`` it uses the index's ``TextField(autocomplete=True)``
    fields, or all searchable fields if there are none.
    """

    requires = Feature.TEXT_AUTOCOMPLETE


@dataclass(frozen=True)
class ValueMatch(FieldNode):
    """A keyword field read by a text search: its whole value equals
    ``value``, or with ``prefix`` starts with it (an equal value scoring
    more), scored with the text's other matches times ``boost``.

    Searches make these of the keyword fields their text nodes read
    (``python_sift.query.keywords``), with ``value`` normalized as the
    field stores it and ``text`` as typed.
    """

    requires = Feature.TEXT_KEYWORD_VALUES
    value: str
    text: str = ""
    boost: float = 1.0
    prefix: bool = False


@dataclass(frozen=True)
class UserQuery(TextNode):
    """Text with the syntax people type into search boxes; see ``python_sift.query.syntax``.

    ``prefix_last=True`` matches the last word as a prefix too, as
    ``Match`` does, when it is a plain word (not quoted or excluded).
    """

    prefix_last: bool = False


@dataclass(frozen=True)
class DocumentIds(Node):
    """Documents with these ids; ``~DocumentIds(...)`` hides them."""

    ids: tuple[str, ...]


@dataclass(frozen=True)
class Everything(Node):
    """Every document, equally relevant: what a search without text finds.

    Only useful inside ``Pinned``, for pins on pages nobody typed into (a
    category page, a landing page): ``Pinned(ids, Everything())`` puts
    ``ids`` first and the rest after, in the search's order.
    """


@dataclass(frozen=True)
class Pinned(Node):
    """``ids`` first, in that order, then the results of ``query``.

    Pinned documents appear even if they don't match ``query``. They lead
    when results are ordered by relevance (the default with text).
    """

    requires = Feature.RANKING_PINNED
    ids: tuple[str, ...]
    query: Node

    def __post_init__(self) -> None:
        # A repeated id keeps its first place; engines reject or misrank repeats.
        object.__setattr__(self, "ids", tuple(dict.fromkeys(self.ids)))

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.query.walk()


class Similarity(StrEnum):
    """How vectors are compared; fixed per field, since engines index by it."""

    COSINE = "cosine"
    DOT_PRODUCT = "dot_product"
    L2 = "l2"


def _check_k(k: int) -> None:
    if type(k) is not int or k < 1:
        raise FieldError("k must be a positive integer.")


@dataclass(frozen=True)
class Nearest(FieldNode):
    """The ``k`` documents whose vectors are closest to ``vector``, closest first.

    Filters narrow the candidates before the nearest are picked, so a
    filtered search still finds up to ``k`` hits. Scores are the engine's
    similarity: higher is closer, but the scale differs per backend.
    """

    requires = Feature.VECTOR_NEAREST
    vector: tuple[float, ...]
    k: int = 10

    def __post_init__(self) -> None:
        _check_k(self.k)
        if not self.vector or not all(map(math.isfinite, self.vector)):
            raise FieldError(
                "A query vector needs at least one value and only finite numbers."
            )


@dataclass(frozen=True)
class NearestText(FieldNode):
    """The ``k`` documents closest to ``text``, once embedded.

    Engines that embed the field themselves get the text; elsewhere the
    field's Python embedder turns it into a ``Nearest`` before the search
    runs (see ``python_sift.query.rewrite``).
    """

    requires = Feature.VECTOR_NEAREST
    text: str
    k: int = 10

    def __post_init__(self) -> None:
        _check_k(self.k)


@dataclass(frozen=True)
class Hybrid(Node):
    """A text query and a vector query, their rankings fused into one.

    ``semantic_ratio`` weighs the vector ranking: 0 is text only, 1 vector
    only. Built with ``Search.hybrid()``.
    """

    text: Node
    vector: Nearest | NearestText
    semantic_ratio: float = 0.5

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.text.walk()
        yield from self.vector.walk()


def transform(node: Node, change: Callable[[Node], Node]) -> Node:
    """``node`` rebuilt bottom-up with ``change`` applied to every node in it.

    Children are transformed first, then ``change`` sees their parent
    rebuilt around them, so what it returns isn't descended into again.
    Children are fields holding a node or a tuple of nodes, so every
    container (``And``, ``Within``, ``Pinned``, ``Hybrid``, an engine's own)
    is covered without being listed. Untouched parts stay the same objects.
    """
    # Every node class is a dataclass; the checks tell the type checker so.
    if not is_dataclass(node) or isinstance(node, type):
        return change(node)
    changes: dict[str, Any] = {}
    for item in fields(node):
        value = getattr(node, item.name)
        if isinstance(value, Node):
            mapped = transform(value, change)
            if mapped is not value:
                changes[item.name] = mapped
        elif isinstance(value, tuple) and value and isinstance(value[0], Node):
            children = tuple(transform(child, change) for child in value)
            if any(a is not b for a, b in zip(children, value, strict=True)):
                changes[item.name] = children
    return change(replace(node, **changes) if changes else node)


def typed_text(node: Node | None) -> str | None:
    """What the visitor typed, when ``node`` is just that text: a text node,
    or the any-of a profile makes of one text matched several ways (words
    and prefixes); ``None`` for anything else."""
    if isinstance(node, TextNode | ValueMatch):
        return node.text
    if isinstance(node, Or) and all(
        isinstance(c, TextNode | ValueMatch) for c in node.children
    ):
        texts = {
            child.text
            for child in node.children
            if isinstance(child, TextNode | ValueMatch)
        }
        if len(texts) == 1:
            return texts.pop()
    return None


def required(nodes: Iterable[Node]) -> Iterator[Node]:
    """The filters every hit meets: ``nodes`` themselves and the parts of
    their ands, not what sits under an or or a not (a hit may be there for
    another reason)."""
    for node in nodes:
        if isinstance(node, And):
            yield from required(node.children)
        else:
            yield node


@dataclass(frozen=True)
class SimilarTo(Node):
    """Documents like ``ids``, by their text in ``fields`` (default: all searchable).

    ``terms`` is how many of their words to search for. The documents
    themselves are left out. Built with ``Search.similar_to()``.
    """

    ids: tuple[str, ...]
    fields: tuple[FieldBoost, ...] = ()
    terms: int = 12
