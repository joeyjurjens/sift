"""Exact similarity over the JSONB vectors stored without pgvector."""

import math

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.sql.expression import Grouping

from python_sift.backends.sql.base import Expr
from python_sift.query.nodes import Similarity


def score(stored: Expr, query: tuple[float, ...], similarity: Similarity) -> Expr:
    # WITH ORDINALITY and PostgreSQL arrays both start at one. Binding the
    # whole query keeps the SQL the same size even for large embeddings.
    elements = sa.func.jsonb_array_elements_text(stored).table_valued(
        "value", with_ordinality="ordinality"
    )
    x = sa.cast(elements.c.value, sa.Double())
    target = Grouping(sa.literal(list(query), pg.ARRAY(sa.Double())))
    y = target[elements.c.ordinality]
    if similarity is Similarity.L2:
        value = 1.0 / (1.0 + sa.func.sum((x - y) * (x - y)))
    else:
        product = sa.func.sum(x * y)
        if similarity is Similarity.COSINE:
            norms = sa.func.sqrt(sa.func.sum(x * x)) * math.hypot(*query)
            # A zero vector has neutral similarity, as on memory and SQLite.
            product = sa.func.coalesce(product / sa.func.nullif(norms, 0.0), 0.0)
        value = (1.0 + product) / 2.0
    return sa.select(value).select_from(elements).scalar_subquery()
