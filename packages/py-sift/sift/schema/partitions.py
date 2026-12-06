"""Partitions: one index class stored as several indexes, one per value.

    class ProductIndex(sift.ModelIndex):
        title = sift.TextField(searchable=True)

        class Meta:
            partitions = sift.Partitions(("en", "nl", "de"), language=True)

Each value gets an index of its own (``shop.product__nl``) with the same
fields, filled from the same objects: an index per language, or per large
customer whose catalog is better kept apart. Writes (``sift.indexing``,
Django's syncing and jobs) go to every partition; a search reads one:
``search.partition("nl")``, else, for language partitions, the search's
or the active language (Django: the request's).

Language partitions analyse text in their language, and a document is
prepared once per language with that language active (Django:
``translation.override``, so django-modeltranslation and the like give
the right column); ``Field(source="title_{partition}")`` reads one column
per partition, and ``prepare_<field>`` methods see ``self.partition``.

Several languages in one document instead: ``sift.schema.translations``. When to
use which: the Languages docs.
"""

from collections.abc import Callable, Generator, Iterable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any

from sift.exceptions import ConfigurationError

activate: Callable[[str], AbstractContextManager[Any]] | None = None
"""What makes a language partition's language active while its documents
are prepared: integrations set it (django-sift: ``translation.override``)."""


@dataclass(frozen=True)
class Partitions:
    values: tuple[str, ...] | Callable[[], Iterable[str]]
    """The partitions, or a function giving them (e.g. the customers with
    a catalog of their own); each is part of an index name, so letters,
    digits, ``-`` and ``_``."""
    language: bool = False
    """Each value is a language: text is analysed in it, documents are
    prepared with it active, and searches pick the search's language."""
    default: str | None = None
    """The partition searches read when they don't pick one; ``None``:
    language partitions read the first, others must pick."""

    def all(self) -> tuple[str, ...]:
        values = self.values
        found = values if isinstance(values, tuple) else tuple(values())
        for value in found:
            if not value or not all(c.isalnum() or c in "-_" for c in value):
                raise ConfigurationError(
                    f"Partition {value!r}: use letters, digits, '-' and '_'."
                )
        return found

    def choose(self, owner: str, language: str | None) -> str:
        """The partition a search reads that didn't pick one."""
        values = self.all()
        if self.language:
            from sift.schema import translations

            requested = (language or translations.active() or "").lower()
            for candidate in (requested, requested.split("-")[0]):
                if candidate in values:
                    return candidate
            return self.default or values[0]
        if self.default is not None:
            return self.default
        raise ConfigurationError(
            f"{owner} is partitioned; pick one: search.partition(...), e.g. in "
            "the view, for the request's customer."
        )

    @contextmanager
    def preparing(self, value: str) -> Generator[None]:
        """What's active while a partition's documents are prepared."""
        if self.language:
            from sift.schema import translations

            with (
                translations.using(value),
                activate(value) if activate is not None else nullcontext(),
            ):
                yield
        else:
            yield
