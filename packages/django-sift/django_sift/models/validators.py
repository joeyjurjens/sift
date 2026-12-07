"""Validators for the JSON the admin stores."""

from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    pass


def validate_groups(value: Any) -> None:
    """The shape and rules of value groups, as ``python_sift.schema.grouping`` checks them."""
    from python_sift.exceptions import ConfigurationError
    from python_sift.schema.grouping import Grouping

    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValidationError(_("Value groups are a list of groups."))
    try:
        Grouping.from_json(value)
    except ConfigurationError as exc:
        raise ValidationError(str(exc)) from exc


MAX_BUCKETS = 20


def validate_buckets(value: Any) -> None:
    """The shape of a buckets list; whether bounds fit the field's type is
    checked where the field is known (``django_sift.configuration.changes``)."""
    if not isinstance(value, list):
        raise ValidationError(_("Buckets are a list."))
    if len(value) > MAX_BUCKETS:
        raise ValidationError(
            _("At most %(limit)d buckets."), params={"limit": MAX_BUCKETS}
        )
    for position, bucket in enumerate(value, start=1):
        if not isinstance(bucket, dict) or not str(bucket.get("label", "")).strip():
            raise ValidationError(
                _("Bucket %(n)d needs a label."), params={"n": position}
            )
        if len(str(bucket["label"])) > 60:
            raise ValidationError(
                _("Bucket %(n)d's label is too long (60 characters at most)."),
                params={"n": position},
            )
        unknown = set(bucket) - {"label", "from", "to"}
        if unknown:
            raise ValidationError(
                _("Bucket %(n)d has unknown keys: %(keys)s."),
                params={"n": position, "keys": ", ".join(sorted(unknown))},
            )


def _not_a_preset(name: str) -> None:
    from python_sift.text.analysis import PRESETS

    if name in PRESETS:
        raise ValidationError(
            _(
                "“%(name)s” is a built-in analyzer, which fields can use as it is. "
                "Pick another name for your own, e.g. “my_%(name)s”."
            ),
            params={"name": name},
        )
