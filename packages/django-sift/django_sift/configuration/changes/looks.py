"""Changes to how a field's values look."""

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift.configuration.changes.base import ChangeError
from django_sift.configuration.looks import KINDS, SOURCES, can_have_looks
from django_sift.models import ValueLook, ValueLookSource
from python_sift.schema.index import Index


def save_looks(
    index: type[Index],
    name: str,
    kind: str,
    values: dict[str, str],
    *,
    only_new: bool = False,
) -> None:
    """One kind of look for a field's values (``value → data``: a raw
    value or a group's label each, see ``django_sift.configuration.looks``). Replaces
    that kind's settings; values with empty data are forgotten. Other kinds
    stay as they are. ``only_new`` only fills values that have none, for
    looks that come with suggestions and mustn't undo a choice made by hand."""
    declared = index.get_fields().get(name)
    if declared is None or not can_have_looks(declared):
        raise ChangeError(
            f"{name} isn't a field of {index._meta.name} whose values can have "
            "looks (words, yes/no or whole numbers)."
        )
    look = KINDS.get(kind)
    if look is None:
        raise ChangeError(f"There's no look {kind!r}; looks: {', '.join(KINDS)}.")
    tidy: dict[str, str] = {}
    for value, data in values.items():
        value = str(value).strip()
        if not value:
            continue
        if len(value) > 200:
            raise ChangeError(f"{value[:40]}…: a value takes 200 characters at most.")
        try:
            tidy[value] = look.clean(str(data))
        except ValidationError as exc:
            raise ChangeError(f"{value}: {'; '.join(exc.messages)}") from exc
    key = {"index_name": index._meta.name, "field_name": name, "kind": kind}
    existing = {row.value: row for row in ValueLook.objects.filter(**key)}
    with transaction.atomic():
        for value, data in tidy.items():
            row = existing.get(value)
            if row is None:
                if data:
                    ValueLook.objects.create(**key, value=value, data=data)
            elif only_new:
                continue
            elif not data:
                row.delete()
            elif row.data != data:
                row.data = data
                row.save(update_fields=["data", "updated_at"])
        if not only_new:
            for value, row in existing.items():
                if value not in tidy:
                    row.delete()


def save_look_sources(index: type[Index], name: str, sources: list[str]) -> None:
    """The look sources a field uses (``django_sift.configuration.looks.SOURCES``), all of
    them: the ones not given are turned off."""
    declared = index.get_fields().get(name)
    if declared is None or not can_have_looks(declared):
        raise ChangeError(
            f"{name} isn't a field of {index._meta.name} whose values can have looks."
        )
    unknown = [source for source in sources if source not in SOURCES]
    if unknown:
        raise ChangeError(
            f"There's no look source {unknown[0]!r}; sources: {', '.join(SOURCES)}."
        )
    key = {"index_name": index._meta.name, "field_name": name}
    with transaction.atomic():
        ValueLookSource.objects.filter(**key).exclude(source__in=sources).delete()
        for source in dict.fromkeys(sources):
            ValueLookSource.objects.get_or_create(
                index_name=index._meta.name, field_name=name, source=source
            )
