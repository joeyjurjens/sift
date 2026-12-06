"""Changes to what autocomplete suggests: the admin's say over the rule."""

from django_sift.models import SuggestedSearch


def decide_suggestion(index_name: str, query: str, *, hidden: bool) -> None:
    """Never suggest ``query`` (``hidden``), or always suggest it to those
    who type its start, however often it's searched."""
    SuggestedSearch.objects.update_or_create(
        index_name=index_name, query=query, defaults={"hidden": hidden}
    )


def reset_suggestion(index_name: str, query: str) -> None:
    """Forget the admin's say: ``query`` follows the rule again."""
    SuggestedSearch.objects.filter(index_name=index_name, query=query).delete()
