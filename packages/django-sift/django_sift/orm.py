"""Filtering searches with Django querysets, on the database backends.

    ArticleIndex.search("climate").filter(
        sift.in_queryset(Article.objects.filter(team__members=request.user))
    )

finds only articles in the queryset, e.g. for permissions kept in tables
the index doesn't hold. On django-sift's PostgreSQL and SQLite backends the
queryset runs as a subquery in the same SQL, so it narrows hits, totals and
facets alike. Search engines can't run SQL; there, filter on indexed fields,
or on ``sift.DocumentIds`` for a small, known set of objects.
"""

import re
from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet, TextField
from django.db.models.functions import Cast

from sift.query.nodes import Node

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
        *(sa.bindparam(name, value) for name, value in names.items())
    )
