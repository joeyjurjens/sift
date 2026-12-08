"""Changes to what a search box's dropdown suggests: the searches (the
admin's say over each one) and what each search page's dropdown shows."""

from typing import TYPE_CHECKING

from django.db import transaction

from django_sift import configuration
from django_sift.configuration.changes.base import ChangeError
from django_sift.models import SearchSuggestions, SuggestedSearch, SuggestionLine
from django_sift.suggestions.definition import MAX_SHOWN, SIZES, Show, SuggestionsEntry
from python_sift.schema.fields import Numeric

if TYPE_CHECKING:
    from django_sift.forms.managed import ManagedForm


def decide_suggestion(index_name: str, query: str, *, hidden: bool) -> None:
    """Never suggest ``query`` (``hidden``), or always suggest it to those
    who type its start, however often it's searched."""
    SuggestedSearch.objects.update_or_create(
        index_name=index_name, query=query, defaults={"hidden": hidden}
    )


def reset_suggestion(index_name: str, query: str) -> None:
    """Forget the admin's say: ``query`` follows the rule again."""
    SuggestedSearch.objects.filter(index_name=index_name, query=query).delete()


def check_suggestions(form: "ManagedForm", entry: SuggestionsEntry) -> None:
    """Raise ``ChangeError`` if ``entry`` can't be what ``form``'s dropdown
    shows: a line on a field the index doesn't have, a price that isn't a
    number, too many of something."""
    for count in (entry.searches, entry.items):
        if count is not None and not 1 <= count <= MAX_SHOWN:
            raise ChangeError(f"Show between 1 and {MAX_SHOWN} at a time.")
    fields = form.index.get_fields()
    for line in entry.lines:
        declared = fields.get(line.name)
        if declared is None:
            raise ChangeError(
                f"{form.index._meta.name} has no field {line.name!r} to show."
            )
        if line.show == Show.PRICE and not isinstance(declared, Numeric):
            raise ChangeError(
                f"{declared.display_label} isn't a number, so it can't show as a price."
            )
        if line.show == Show.IMAGE and line.size not in SIZES:
            raise ChangeError(f"A picture is {', '.join(map(str, SIZES))} pixels wide.")


def save_suggestions(form: "ManagedForm", entry: SuggestionsEntry) -> None:
    """Make ``entry`` the admin's changes to ``form``'s suggestions,
    replacing the ones before."""
    check_suggestions(form, entry)
    with transaction.atomic():
        saved, _created = SearchSuggestions.objects.update_or_create(
            form=form.key,
            defaults={
                "searches_shown": entry.searches_shown,
                "searches": entry.searches,
                "items_shown": entry.items_shown,
                "items": entry.items,
            },
        )
        saved.lines.all().delete()
        SuggestionLine.objects.bulk_create(
            SuggestionLine(
                suggestions=saved,
                field=line.name,
                show=line.show,
                position=position,
                labelled=line.labelled,
                size=line.size,
                currency=line.currency,
            )
            for position, line in enumerate(entry.lines, start=1)
        )
        # bulk_create sends no signals: tell every process.
        configuration.loader.changed()


def reset_suggestions(form: "ManagedForm") -> None:
    """Forget the admin's changes: ``form``'s suggestions follow its code."""
    SearchSuggestions.objects.filter(form=form.key).delete()
