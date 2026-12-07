"""Searches the autocomplete suggests as visitors type (``AutocompleteView``'s
``searches``): the ones an admin added first (``models.SuggestedSearch``),
then the popular searches of each source in ``sources``.

``django_sift.contrib.analytics`` adds a source when installed: the
searches many visitors made that mostly found something. Without it, only
the admin's own are suggested. A search the admin hid is never suggested,
whichever source offers it.
"""

from collections.abc import Callable, Collection

from django.db.models import Q

from python_sift.query.spelling import typed_words

type Source = Callable[[str, str, int, Collection[str]], list[str]]
"""Popular searches for ``(index_name, typed, limit, hidden)``: up to
``limit`` normalised searches matching ``typed`` (``matching``), none of
``hidden``, most popular first."""

sources: list[Source] = []

MAX_LENGTH = 200


def normalise(text: str) -> str:
    """Search text as it's suggested and recorded: lowercase words, without
    punctuation."""
    return " ".join(typed_words(text))[:MAX_LENGTH]


def matching(typed: str) -> Q:
    """Searches suggested for ``typed`` (normalised): those starting with
    it, or with a word that does."""
    return Q(query__startswith=typed) | Q(query__contains=f" {typed}")


def suggested_searches(index_name: str, text: str, limit: int) -> list[str]:
    """Searches to suggest to someone typing ``text``: the admin's own,
    then the sources'."""
    from django_sift.models import SuggestedSearch

    typed = normalise(text)
    if not typed or limit <= 0:
        return []
    decided = SuggestedSearch.objects.filter(matching(typed), index_name=index_name)
    hidden = set(decided.filter(hidden=True).values_list("query", flat=True))
    found = list(decided.filter(hidden=False).values_list("query", flat=True))
    for source in sources:
        found += source(index_name, typed, limit * 2, hidden)
    return [query for query in dict.fromkeys(found) if query != typed][:limit]
