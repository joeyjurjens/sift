"""Changes to the search rules: synonyms and stopwords."""

from django_sift.models import StopwordList, SynonymRule
from python_sift.query import stopwords


def delete_synonym(rule: SynonymRule) -> None:
    rule.delete()


def toggle_synonym(rule: SynonymRule) -> bool:
    """Turn a rule off when on and on when off; returns whether it's on now."""
    rule.enabled = not rule.enabled
    rule.save(update_fields=["enabled", "updated_at"])
    return rule.enabled


def save_stopwords(index_name: str, words: str, language: str = "") -> bool:
    """Set the index's own stopwords, for searches in ``language`` ("": in
    every language); returns whether it has any now. Text without words
    forgets the list, so only the others apply."""
    own = StopwordList.objects.filter(index_name=index_name, language=language).first()
    if not stopwords.parse(words):
        if own is not None:
            own.delete()
        return False
    own = own or StopwordList(index_name=index_name, language=language)
    own.words = words
    own.enabled = True
    own.save()
    return True
