"""Partitions: one index class stored as several indexes, one per value.

    class ProductIndex(sift.ModelIndex):
        title = sift.TextField(searchable=True)

        class Meta:
            partitions = sift.Partitions(("en", "nl", "de"), language=True)

Each value gets an index of its own (``shop.product__nl``) with the same
fields, filled from the same objects: an index per language, or per large
customer whose catalog is better kept apart. Writes (``python_sift.indexing``,
Django's syncing and jobs) go to every partition; a search reads one:
``search.partition("nl")``, else, for language partitions, the search's
or the active language (Django: the request's).

Language partitions analyse text in their language, and a document is
prepared once per language with that language active (Django:
``translation.override``, so django-modeltranslation and the like give
the right column); ``Field(source="title_{partition}")`` reads one column
per partition, and ``prepare_<field>`` methods see ``self.partition``.

Several languages in one document instead: ``python_sift.schema.translations``. When to
use which: the Languages docs.
"""

from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any

from python_sift.exceptions import ConfigurationError, InvalidSearch
from python_sift.schema.names import INDEX_NAME_PART

activate: Callable[[str], AbstractContextManager[Any]] | None = None
"""What makes a language partition's language active while its documents
are prepared: integrations set it (django-sift: ``translation.override``)."""


@dataclass(frozen=True)
class Partitions:
    values: Sequence[str] | Callable[[], Iterable[str]]
    """The partitions (a list or tuple), or a function giving them (e.g.
    the customers with a catalog of their own); each is part of an index
    name, so letters, digits, ``-`` and ``_``."""
    language: bool = False
    """Each value is a language: text is analysed in it, documents are
    prepared with it active, and searches pick the search's language."""
    default: str | None = None
    """The partition searches read when they don't pick one; ``None``:
    language partitions read the first, others must pick."""

    def __post_init__(self) -> None:
        # Kept as a tuple so equal partitions compare equal and the
        # dataclass stays hashable, whether a list or a tuple was given.
        if isinstance(self.values, Sequence):
            object.__setattr__(self, "values", _sequence(self.values))

    def all(self) -> tuple[str, ...]:
        """The partitions now. A function giving them runs on every call, so
        an operation over all partitions asks once and keeps the answer."""
        values = self.values
        found = _sequence(values if isinstance(values, Sequence) else values())
        for value in found:
            INDEX_NAME_PART.check(value, "partition")
        return found

    def choose(self, owner: str, language: str | None) -> str:
        """The partition a search reads that didn't pick one."""
        values = self.all()
        if self.language:
            from python_sift.schema import translations

            return translations.resolve_language(
                language or translations.active(), values, self.default or values[0]
            )
        if self.default is not None:
            return self.default
        raise InvalidSearch(
            f"{owner} is partitioned; pick one: search.partition(...), e.g. in "
            "the view, for the request's customer."
        )

    @contextmanager
    def preparing(self, value: str) -> Generator[None]:
        """What's active while a partition's documents are prepared."""
        if self.language:
            from python_sift.schema import translations

            with (
                translations.using(value),
                activate(value) if activate is not None else nullcontext(),
            ):
                yield
        else:
            yield


def _sequence(values: Iterable[str]) -> tuple[str, ...]:
    # A string is a sequence of strings too; taking it as one partition
    # per letter would be a silent mistake.
    if isinstance(values, str):
        raise ConfigurationError(
            f"Partitions take a list of values, not the string {values!r}: "
            f"write Partitions([{values!r}])."
        )
    return tuple(values)
