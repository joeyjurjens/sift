"""Changes to search profiles: which fields a search reads, and how."""

from dataclasses import dataclass
from typing import Any

from django.db import transaction

from django_sift.configuration.changes.base import ChangeError, check_name
from django_sift.models import ProfileField, SearchProfile
from python_sift.exceptions import ConfigurationError
from python_sift.query.profiles import Matching, Profile, Searched, Words
from python_sift.schema.index import Index


@dataclass
class ProfileEntry:
    """One field a profile reads: its weight and how it matches."""

    field: str
    boost: float = 1.0
    match: str = "words"


def save_profile(
    index: type[Index],
    key: str,
    entries: list[ProfileEntry],
    *,
    label: str = "",
    description: str = "",
    words: str = Words.ANY,
    relax: bool = False,
) -> SearchProfile:
    """Store what the profile ``key`` reads, replacing the code's profile of
    that key (or adding one). Every entry must be a searchable field of the
    index, with a weight above 0. ``words`` and ``relax`` say how many of
    the typed words a result needs (``python_sift.query.profiles.Words``)."""
    if words not in Words:
        raise ChangeError(f"Words is one of {', '.join(w.value for w in Words)}.")
    check_name(key, "A profile's key")
    if not entries:
        raise ChangeError("A profile reads at least one field.")
    try:
        draft = Profile.of(
            key,
            tuple(Searched(e.field, e.boost, Matching(e.match)) for e in entries),
        )
    except ValueError as exc:
        raise ChangeError(
            f"Matching is one of {', '.join(m.value for m in Matching)}."
        ) from exc
    seen = {(e.field, e.match) for e in entries}
    if len(seen) != len(entries):
        raise ChangeError("A field is listed twice with the same matching.")
    try:
        draft.check(index._meta.name, {**index.get_fields(), **index._translated})
    except ConfigurationError as exc:
        raise ChangeError(str(exc)) from exc
    with transaction.atomic():
        profile, _created = SearchProfile.objects.update_or_create(
            index_name=index._meta.name,
            key=key,
            defaults={
                "label": label,
                "description": description,
                "words": words,
                "relax": relax,
            },
        )
        profile.fields.all().delete()
        ProfileField.objects.bulk_create(
            ProfileField(profile=profile, field=e.field, boost=e.boost, match=e.match)
            for e in entries
        )
    return profile


def add_to_profile(
    index: type[Index],
    key: str,
    field: str,
    *,
    match: str = "prefix",
    boost: float = 1.0,
    replace: bool = False,
) -> SearchProfile:
    """Add ``field`` to what the profile ``key`` reads, keeping the rest of
    it as it is now (the admin's, the code's, or made from the fields), e.g.
    an "as you type" variant to the ``autocomplete`` search. ``replace``
    drops the ways the profile read the field before."""
    current = index.get_profiles().get(key)
    entries = [
        ProfileEntry(entry.name, entry.boost, entry.match.value)
        for entry in (current.entries if current is not None else ())
        if not (replace and entry.name == field)
    ]
    if any(entry.field == field and entry.match == match for entry in entries):
        raise ChangeError(f"The profile {key!r} already reads {field} that way.")
    entries.append(ProfileEntry(field, boost, match))
    return save_profile(index, key, entries, **profile_settings_now(index, key))


def profile_settings_now(index: type[Index], key: str) -> dict[str, Any]:
    """The profile ``key``'s settings besides its fields, as they are now,
    for a change to its fields that leaves them be."""
    stored = SearchProfile.objects.filter(index_name=index._meta.name, key=key).first()
    if stored is not None:
        return {
            "label": stored.label,
            "description": stored.description,
            "words": stored.words,
            "relax": stored.relax,
        }
    current = index.get_profiles().get(key)
    if current is None:
        return {}
    return {
        "label": current.label,
        "description": current.description,
        "words": current.words.value,
        "relax": current.relax,
    }


def reset_profile(index: type[Index], key: str) -> None:
    """Forget the admin's profile ``key``: the code's applies again (or, for
    one the admin added, it's gone)."""
    deleted, _ = SearchProfile.objects.filter(
        index_name=index._meta.name, key=key
    ).delete()
    if not deleted:
        raise ChangeError(f"{index._meta.name} has no profile {key!r} set here.")
