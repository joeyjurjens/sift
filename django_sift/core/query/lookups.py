"""Keyword lookups: ``Q(price__gte=10)`` and ``filter(category="news")``.

They exist for callers whose field names arrive as strings (forms, URL
parameters, admin configuration); each lookup name maps to a builder that
returns query nodes. ``register_lookup`` adds new ones.
"""

from collections.abc import Callable
from functools import partial
from typing import Any

from django_sift.core.exceptions import FieldError
from django_sift.core.query.nodes import (
    And,
    AnyOf,
    Compare,
    Comparison,
    Exists,
    Node,
    Not,
    Range,
    StartsWith,
)

type LookupBuilder = Callable[[str, Any], Node]

lookups: dict[str, LookupBuilder] = {}


def register_lookup(name: str) -> Callable[[LookupBuilder], LookupBuilder]:
    """Make ``field__<name>=value`` available to ``Q()`` and ``filter(**kwargs)``.

    Backends can register lookups that build their own (family-specific)
    nodes; those are then rejected on other backends like any such node.
    """

    def decorator(builder: LookupBuilder) -> LookupBuilder:
        lookups[name] = builder
        return builder

    return decorator


def _compare(op: Comparison, field: str, value: Any) -> Node:
    return Compare(field, op, value)


for _name, _op in {
    "exact": Comparison.EQ,
    "gt": Comparison.GT,
    "gte": Comparison.GTE,
    "lt": Comparison.LT,
    "lte": Comparison.LTE,
}.items():
    register_lookup(_name)(partial(_compare, _op))


@register_lookup("in")
def _in(field: str, value: Any) -> Node:
    return AnyOf(field, tuple(value))


@register_lookup("range")
def _range(field: str, value: Any) -> Node:
    lower, upper = value
    return Range(field, gte=lower, lte=upper)


@register_lookup("isnull")
def _isnull(field: str, value: Any) -> Node:
    return Not(Exists(field)) if value else Exists(field)


@register_lookup("startswith")
def _startswith(field: str, value: Any) -> Node:
    return StartsWith(field, value)


def Q(**kwargs: Any) -> Node:  # noqa: N802 - mirrors django.db.models.Q
    """Build filter nodes from ``field__lookup=value`` keywords.

    Lookup names follow Django's (``exact``, ``in``, ``gte``, ``isnull``…).
    Meant for callers whose field names are only known at runtime (forms,
    URL parameters, admin configuration, MCP); code that knows its fields
    should use typed expressions such as ``ArticleIndex.price >= 10``.
    """
    if not kwargs:
        raise ValueError("Q() needs at least one field lookup.")
    nodes: list[Node] = []
    for key, value in kwargs.items():
        field, _, name = key.partition("__")
        builder = lookups.get(name or "exact")
        if builder is None:
            raise FieldError(
                f"Unknown lookup {name!r} in {key!r}. "
                f"Available: {', '.join(sorted(lookups))}."
            )
        nodes.append(builder(field, value))
    return nodes[0] if len(nodes) == 1 else And(tuple(nodes))
