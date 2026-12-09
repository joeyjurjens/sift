"""Changes to an index's typo rules (``python_sift.query.typos``)."""

import logging
from collections.abc import Iterable

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift.configuration.changes.base import ChangeError
from django_sift.models import TypoRules
from python_sift.query import typos
from python_sift.schema.index import Index

logger = logging.getLogger(__name__)


def save_typos(
    index: type[Index],
    *,
    one_from: int,
    two_from: int | None,
    numbers: bool = False,
    exact: Iterable[str] = (),
) -> TypoRules:
    """Store which typos ``index``'s searches forgive, replacing the code's,
    and give them to engines that keep them per index."""
    rules = TypoRules.objects.filter(index_name=index._meta.name).first() or (
        TypoRules(index_name=index._meta.name)
    )
    rules.one_from = one_from
    rules.two_from = two_from
    rules.numbers = numbers
    rules.exact = "\n".join(exact)
    try:
        rules.full_clean()
    except ValidationError as exc:
        raise ChangeError(" ".join(exc.messages)) from exc
    rules.save()
    transaction.on_commit(lambda: push(index))
    return rules


def reset_typos(index: type[Index]) -> None:
    """Forget the admin's typo rules for ``index``: the code's apply again,
    or each engine's own."""
    deleted, _ = TypoRules.objects.filter(index_name=index._meta.name).delete()
    if not deleted:
        raise ChangeError(f"{index._meta.name} has no typo rules set here.")
    transaction.on_commit(lambda: push(index))


def push(index: type[Index]) -> None:
    """Give ``index``'s backends its current typo rules. Failures are
    logged: the next setup or rebuild gives them again."""
    from django_sift import configuration
    from python_sift.backends.base.handler import backends

    configuration.loader.invalidate()
    for alias in index._meta.backends:
        try:
            for stored in index.partitions():
                backends[alias].set_typos(stored, typos.for_index(stored))
        except Exception:  # noqa: BLE001 - logged; given again on setup/rebuild
            logger.warning(
                "Couldn't give %s's typo rules to %s.",
                index._meta.name,
                alias,
                exc_info=True,
            )
