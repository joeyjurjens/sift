"""Template filters for the search console's pages."""

from datetime import datetime, timedelta
from typing import Any

from django import template
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _

from django_sift.console.controls import on

register = template.Library()


@register.filter
def ago(moment: datetime | None) -> str:
    """How long ago ``moment`` was, as "just now" within a minute (where
    Django's ``timesince`` says "0 minutes")."""
    if moment is None:
        return ""
    if timezone.now() - moment < timedelta(minutes=1):
        return _("just now")
    return _("%(since)s ago") % {"since": timesince(moment)}


@register.filter
def yes(value: Any) -> bool:
    """Whether a Yes | No setting's value (``True``, ``"yes"``) is yes: a
    posted ``"no"`` is a string, so true to the template language."""
    return on(value)


@register.filter
def kind_label(kind: str) -> str:
    """A conversion's kind as words: "add_to_cart" is "add to cart"."""
    return kind.replace("_", " ").replace("-", " ")
