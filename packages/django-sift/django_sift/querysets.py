"""Searches that start from a queryset: ``ArticleIndex.search_in(queryset)``.

Django scopes data well (``Article.objects.published().filter(section=s)``,
Wagtail's ``Page.objects.live().descendant_of(blog)``); sift searches it
well. ``ModelIndex.search_in()`` turns a queryset into the index's search,
typed as ever, with the queryset's filters and ordering applied by the
engine, so code goes on with sift's API::

    search = ArticleIndex.search_in(Article.objects.published())
    search.query("django").filter(ArticleIndex.views > 100).execute()

Filters translate where they mean exactly the same: ``exact``, ``in``,
comparisons, ``range``, ``startswith``, ``isnull``, on the index's
filterable fields (a field reads a model field of its name, or its
``source``) and the primary key (by document id), combined with and, or
and not as in the query. Anything else (a join to another model, a
subquery, a case-insensitive match, SQL) raises ``Untranslatable``,
naming it: filter on an index field instead. Nothing is dropped or
approximated.

How an index maps model fields and subclasses is its own to say
(``ModelIndex.queryset_field``, ``ModelIndex.queryset_types``): an index
holding several models (django-sift-modelsearch's) tells types apart.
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

from sift.query.nodes import (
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
from sift.query.sorting import Sort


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


def _plain(value: Any) -> Any:
    """A value as the index stores it, or ``Untranslatable``."""
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, models.Model):
        return value.pk
    if isinstance(value, uuid.UUID):
        return str(value)
    if value is None or isinstance(
        value, str | int | float | bool | Decimal | dt.date | dt.datetime
    ):
        return value
    raise Untranslatable(f"a value of type {type(value).__name__}")


def translate(
    queryset: models.QuerySet[Any], field_name: Callable[[models.Field[Any, Any]], str]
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
    field_name: Callable[[models.Field[Any, Any]], str],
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
    lookup: Lookup[Any],
    model: type[models.Model],
    field_name: Callable[[models.Field[Any, Any]], str],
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
            return DocumentIds((str(_plain(rhs)),))
        if kind == "in":
            return DocumentIds(tuple(str(_plain(value)) for value in rhs))
        raise Untranslatable(f"the {kind!r} lookup on the primary key")
    if kind == "exact":
        value = _plain(rhs)
        return (
            Not(Exists(name)) if value is None else Compare(name, Comparison.EQ, value)
        )
    if kind == "in":
        return AnyOf(name, tuple(_plain(value) for value in rhs))
    if kind in COMPARISONS:
        return Compare(name, COMPARISONS[kind], _plain(rhs))
    if kind == "range":
        low, high = rhs
        return Range(name, gte=_plain(low), lte=_plain(high))
    if kind == "startswith" and isinstance(rhs, str):
        return StartsWith(name, rhs)
    if kind == "isnull":
        return Not(Exists(name)) if rhs else Exists(name)
    raise Untranslatable(f"the {kind!r} lookup")


def ordering(index: Any, queryset: models.QuerySet[Any]) -> tuple[Sort, ...]:
    """The queryset's explicit ``order_by()`` as sift sorts."""
    found = []
    for item in queryset.query.order_by:
        if not isinstance(item, str) or "__" in item or item in ("?", "pk", "-pk"):
            raise Untranslatable(f"ordering by {item!r}")
        name = index.queryset_field(queryset.model._meta.get_field(item.lstrip("-")))
        if name == PK or not index.get_field(name).sortable:
            raise Untranslatable(f"ordering by {item!r}: not sortable in the index")
        found.append(Sort(name, descending=item.startswith("-")))
    return tuple(found)


def scoped(index: Any, queryset: models.QuerySet[Any]) -> Any:
    """``index``'s search narrowed as ``queryset`` is; see ``search_in``."""
    model = queryset.model
    if not issubclass(model, index.get_model()):
        raise Untranslatable(
            f"{index._meta.name} holds {index.get_model()._meta.label}, "
            f"not {model._meta.label}"
        )
    found = (
        *translate(queryset, index.queryset_field),
        *index.queryset_types(model),
    )
    search = index.search()
    if found:
        search = search.filter(*found)
    sorts = ordering(index, queryset)
    return search.order_by(*sorts) if sorts else search
