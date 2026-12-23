"""Filtering searches with Django querysets, on every backend.

    ArticleIndex.search("climate").filter(
        sift.in_queryset(Article.objects.filter(team__members=request.user))
    )

finds only articles in the queryset: any queryset Django can express
(joins, subqueries, permissions kept in other tables, a manager's
``published()``, Wagtail's ``live().descendant_of(blog)``). It's an
ordinary filter, so it combines with other filters and facets.

How it runs depends on the backend. django-sift's PostgreSQL and SQLite
backends run the queryset as a subquery in the same SQL, with no limit.
Search engines can't run SQL: there the queryset's primary keys are read
first (one query) and the engine filters on those document ids, up to
``SEARCH_QUERYSET_LIMIT`` (10,000) objects; a larger queryset raises
``TooManyObjects`` rather than sending a huge list with every search. For
large scopes, filter on a field the index stores instead.

Searches filtered this way aren't served from the result cache on search
engines: the ids are read for each search, so the scope is the database's
as it is.
"""

import re
from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet, TextField
from django.db.models.functions import Cast

from python_sift.exceptions import SiftError
from python_sift.query import ranking, rewrite
from python_sift.query.nodes import And, DocumentIds, Node, Not, Or

FAMILY = "django-database"
"""The node family of the Django database backends."""


@dataclass(frozen=True)
class InQueryset(Node):
    """Documents whose id is the primary key of a row of a queryset.

    Holds the queryset's SQL and parameters, not the queryset, so searches
    stay plain data (cacheable, comparable).
    """

    family = FAMILY
    sql: str
    params: tuple[Any, ...]
    database: str


def in_queryset(queryset: QuerySet[Any]) -> InQueryset:
    """A filter: only documents of objects in ``queryset`` (see the module docs).

    Document ids are the primary keys, as ``ModelIndex`` makes them.
    """
    ids = queryset.annotate(sift_id=Cast("pk", output_field=TextField())).values(
        "sift_id"
    )
    sql, params = ids.query.sql_with_params()
    return InQueryset(sql, tuple(params), queryset.db)


_PLACEHOLDER = re.compile(r"%%|%s")


def as_text(node: InQueryset) -> Any:
    """The queryset's SQL as a SQLAlchemy ``text()``, its values bound."""
    import sqlalchemy as sa

    names: dict[str, Any] = {}

    def replace(match: re.Match[str]) -> str:
        if match.group() == "%%":
            return "%"
        name = f"sift_qs_{len(names)}"
        names[name] = node.params[len(names)]
        return f":{name}"

    # Escape the SQL's own colons (PostgreSQL's ::text casts), then turn
    # Django's %s placeholders into SQLAlchemy's named parameters.
    escaped = node.sql.replace(":", "\\:")
    return sa.text(_PLACEHOLDER.sub(replace, escaped)).bindparams(
        # Unique, since one search can hold several querysets.
        *(sa.bindparam(name, value, unique=True) for name, value in names.items())
    )


LIMIT = 10_000
"""Default for ``SEARCH_QUERYSET_LIMIT``."""


class TooManyObjects(SiftError):
    """A queryset too large to send to a search engine as document ids."""


def limit() -> int:
    from django.conf import settings

    return int(getattr(settings, "SEARCH_QUERYSET_LIMIT", LIMIT))


def ids_of(node: InQueryset) -> DocumentIds:
    """The queryset's primary keys, read now, as a document-id filter."""
    from django.db import connections

    most = limit()
    with connections[node.database].cursor() as cursor:
        cursor.execute(
            f"SELECT sift_id FROM ({node.sql}) AS sift_ids LIMIT %s",
            (*node.params, most + 1),
        )
        found = tuple(str(row[0]) for row in cursor.fetchall())
    if len(found) > most:
        raise TooManyObjects(
            f"The queryset holds more than {most} objects, too many to send to "
            "a search engine as document ids with every search. Filter on a "
            "field the index stores instead, or raise SEARCH_QUERYSET_LIMIT."
        )
    return DocumentIds(found)


def _resolved(node: Any) -> Any:
    if isinstance(node, InQueryset):
        # A check only needs the node's kind, and may run before migrating.
        return DocumentIds(()) if rewrite.checking.get() else ids_of(node)
    if isinstance(node, And | Or):
        return type(node)(tuple(_resolved(child) for child in node.children))
    if isinstance(node, Not):
        return Not(_resolved(node.child))
    return node


def resolve(index: Any, spec: Any, backend: Any) -> Any:
    """For backends that can't run SQL: querysets as their ids (registered
    in ``apps.ready`` as a resolver, see ``python_sift.query.rewrite``)."""
    from dataclasses import replace

    if backend.accepts(FAMILY) or not any(
        isinstance(item, InQueryset)
        for node in (*spec.filters, *ranking.conditions(spec.boosts))
        for item in node.walk()
    ):
        return spec
    # Read from the database for each search: never served stale from the cache.
    return replace(
        spec,
        filters=tuple(_resolved(node) for node in spec.filters),
        boosts=ranking.map_conditions(spec.boosts, _resolved),
        cache=False,
    )
