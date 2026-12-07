"""Variants: fields with no value of their own, holding another field's
value stored another way (exact, as you type, grouped), declared in code
(``Field(variant_of=...)``) or added by configuration."""

from collections.abc import Mapping
from typing import Any

from python_sift.exceptions import ConfigurationError
from python_sift.schema.fields import Field, ListField


def check_variant(
    owner: str, name: str, target: str, fields: Mapping[str, Field[Any]]
) -> Field[Any]:
    """The field ``target`` the variant ``name`` is of; raises unless it
    holds a value of its own a variant can store."""
    source = fields.get(target)
    if source is None:
        raise ConfigurationError(
            f"{owner}.{name} is a variant of {target!r}, which isn't a field."
        )
    if source.variant_of is not None:
        raise ConfigurationError(
            f"{owner}.{name} is a variant of {target}, itself a variant of "
            f"{source.variant_of}; make it a variant of {source.variant_of}."
        )
    if source.parent is not None:
        raise ConfigurationError(
            f"{owner}.{name}: variants of an object's fields aren't supported; "
            f"{target} is part of one."
        )
    return source


def check_variants(owner: str, fields: Mapping[str, Field[Any]]) -> None:
    """Each variant names a field it can be a variant of, of a shape it can
    store: one value can't fill a list's many, and a list can't be squeezed
    into one value."""
    for name, field in fields.items():
        if field.variant_of is None:
            continue
        source = check_variant(owner, name, field.variant_of, fields)
        if isinstance(source, ListField) and not isinstance(field, ListField):
            raise ConfigurationError(
                f"{owner}.{name} holds one value but {field.variant_of} holds "
                "several: declare it as a ListField."
            )
