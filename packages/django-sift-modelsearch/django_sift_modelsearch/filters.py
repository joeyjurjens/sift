"""A queryset's filters as sift filters, where they mean exactly the same,
for the backend: modelsearch hands each search its queryset (in Wagtail,
pages under a section, in a locale, live, the user's own).

What the index can filter on becomes a sift filter the engine applies
(``exact``, ``in``, comparisons, ``range``, ``startswith`` for the page
tree, ``isnull``, the primary key by document id), combined with and, or
and not as in the query. Anything else (a join to another model, a
subquery, a case-insensitive match, SQL) raises ``Untranslatable``; the
backend then lets the database apply the queryset to the engine's
candidates, so no filter is ever dropped or approximated.

In your own code, filter with ``sift.in_queryset(queryset)`` instead: any
queryset, run by the database (see ``django_sift.orm``).
"""

import datetime as dt
import uuid
from collections.abc import Callable
from decimal import Decimal
from enum import Enum
from typing import Any

from django.db import models
from django.db.models.expressions import Col
from django.db.models.lookups import Lookup
from django.db.models.sql.where import NothingNode, WhereNode

from python_sift.query.nodes import (
    And,
    AnyOf,
    Compare,
    Comparison,
    DocumentIds,
    Exists,
    Node,
    Not,
    Or,
    Range,
    StartsWith,
)

type ModelField = models.Field[Any, Any]
type FieldName = Callable[[ModelField], str]
"""How the backend names a model field in the index."""


class Untranslatable(Exception):
    """A filter sift can't apply exactly; the database applies it instead."""


PK = "pk"
"""What ``field_name`` gives for the primary key: documents by id."""


COMPARISONS = {
    "gt": Comparison.GT,
    "gte": Comparison.GTE,
    "lt": Comparison.LT,
    "lte": Comparison.LTE,
}


def plain_value(value: Any, *, strict: bool = True) -> Any:
    """A value as the index stores it: ids, text, numbers, dates. Any other
    value is ``Untranslatable`` when ``strict`` (a filter must mean exactly
    what the database's does); else, when indexing, it's kept as its text."""
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, models.Model):
        return value.pk
    if isinstance(value, uuid.UUID):
        return str(value)
    if value is None or isinstance(
        value, str | int | float | bool | Decimal | dt.date | dt.time
    ):
        return value
    if strict:
        raise Untranslatable(f"a value of type {type(value).__name__}")
    if isinstance(value, list | tuple):
        return value
    return str(value)


def translate(
    queryset: models.QuerySet[Any], field_name: FieldName
) -> tuple[Node, ...]:
    """``queryset``'s filters as sift filters. ``field_name`` gives the
    index field for a model field, or raises ``Untranslatable``."""
    where = queryset.query.where
    if not where.children:
        return ()
    return (_node(where, queryset.model, field_name),)


def _node(
    node: Any,
    model: type[models.Model],
    field_name: FieldName,
) -> Node:
    if isinstance(node, NothingNode):
        return DocumentIds(())  # .none(): nothing matches
    if isinstance(node, WhereNode):
        children = tuple(_node(child, model, field_name) for child in node.children)
        combined: Node = (
            children[0]
            if len(children) == 1
            else (And(children) if node.connector == "AND" else Or(children))
        )
        return Not(combined) if node.negated else combined
    if isinstance(node, Lookup):
        return _lookup(node, model, field_name)
    raise Untranslatable(f"a {type(node).__name__} clause")


def _lookup(
    lookup: "Lookup[Any]",
    model: type[models.Model],
    field_name: FieldName,
) -> Node:
    lhs = lookup.lhs
    if not isinstance(lhs, Col):
        raise Untranslatable(f"a filter on {type(lhs).__name__}")
    target = lhs.target
    # The model's own columns, or an ancestor's (a page type's Page fields);
    # a joined model's are another table's.
    owner = target.model._meta.concrete_model
    if owner is None or not issubclass(model, owner):
        raise Untranslatable(f"a filter across a join ({target.model.__name__})")
    name = field_name(target)
    rhs = lookup.rhs
    if hasattr(rhs, "resolve_expression") or hasattr(rhs, "as_sql"):
        raise Untranslatable("a filter against an expression or subquery")
    kind = lookup.lookup_name
    if name == PK:
        # The document ids are the primary keys, as text.
        if kind == "exact" and rhs is not None:
            return DocumentIds((str(plain_value(rhs)),))
        if kind == "in":
            return DocumentIds(tuple(str(plain_value(value)) for value in rhs))
        raise Untranslatable(f"the {kind!r} lookup on the primary key")
    if kind == "exact":
        value = plain_value(rhs)
        return (
            Not(Exists(name)) if value is None else Compare(name, Comparison.EQ, value)
        )
    if kind == "in":
        return AnyOf(name, tuple(plain_value(value) for value in rhs))
    if kind in COMPARISONS:
        return Compare(name, COMPARISONS[kind], plain_value(rhs))
    if kind == "range":
        low, high = rhs
        return Range(name, gte=plain_value(low), lte=plain_value(high))
    if kind == "startswith" and isinstance(rhs, str):
        return StartsWith(name, rhs)
    if kind == "isnull":
        return Not(Exists(name)) if rhs else Exists(name)
    raise Untranslatable(f"the {kind!r} lookup")
