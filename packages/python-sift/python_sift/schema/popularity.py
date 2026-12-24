"""Popularity: how much visitors click and buy each document, as a field.

    class ProductIndex(sift.Index):
        title = sift.TextField()
        popularity = sift.PopularityField()

Its values, from 0 (nobody) to 1 (the most popular), aren't on the source
objects: they're read from what measures them, for a whole batch of
documents at once. django-sift's analytics app is one such source; anything
else works through ``use()``::

    popularity.use(lambda index, ids: sales_scores(index._meta.name, ids))

Text searches ranked by relevance then lift popular documents without
further code (``python_sift.query.popularity``).
"""

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import ConfigurationError
from python_sift.schema.fields import FloatField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Source = Callable[[type["Index"], Sequence[str]], Mapping[str, float]]
"""The scores of the documents with these ids; ids left out score 0. A
partitioned index is asked about as a whole, not per partition."""

source: Source | None = None

BOOST = 0.5
MAX_BOOST = 1000


def use(found: Source | None) -> None:
    """Read every ``PopularityField`` from ``found``; ``None`` for none."""
    global source
    source = found


class PopularityField(FloatField[float]):
    """How popular each document is, from 0 to 1; see the module docs.

    ``boost`` is the weight popularity has in text searches: their score is
    multiplied by ``1 + boost * ln(1 + popularity)``, so by at most 1.35 at
    the default of 0.5, and by 1.69 at 1. It decides between similar matches
    without burying a clearly better one. 0 leaves the ranking alone; the
    field can then still be sorted by, or given to ``Search.boost()``.
    """

    batched = True

    def __init__(
        self,
        *,
        boost: float = BOOST,
        filterable: bool = False,
        label: str = "",
        description: str = "",
        options: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        if type(boost) not in (int, float) or not 0 <= boost <= MAX_BOOST:
            raise ConfigurationError(
                f"A PopularityField's boost is between 0 and {MAX_BOOST}, not {boost!r}."
            )
        super().__init__(
            sortable=True,
            filterable=filterable,
            label=label,
            description=description,
            options=options or {},
            translate=False,
            per=False,
        )
        self.boost = float(boost)

    def read_many(self, index: type["Index"], ids: Sequence[str]) -> Mapping[str, Any]:
        if source is None:
            raise ConfigurationError(
                f"{index._meta.name}.{self.name} has nothing measuring popularity. "
                'In Django, add "django_sift.contrib.analytics" to INSTALLED_APPS; '
                "elsewhere, give python_sift.schema.popularity.use() a source."
            )
        return source(index, ids)

    def normalize(self, value: Any) -> float:
        return 0.0 if value is None else float(value)


def fields_of(index: type["Index"]) -> tuple[PopularityField, ...]:
    return tuple(
        field
        for field in index.get_fields().values()
        if isinstance(field, PopularityField)
    )


def ranking_fields(index: type["Index"]) -> tuple[PopularityField, ...]:
    """The popularity fields that lift text searches of ``index``: those
    with a boost, stored so that engines can rank by them."""
    return tuple(
        field
        for field in fields_of(index)
        if field.boost and (field.sortable or field.filterable)
    )
