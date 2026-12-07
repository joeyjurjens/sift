"""Where the console runs: the frame around its pages."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import django
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse

from django_sift.models import SearchIndex


def _no_list(app_label: str, model: str) -> str | None:
    return None


@dataclass(frozen=True)
class Host:
    frame: str
    """The template console pages extend: the host's chrome around them."""
    wrap: Callable[[Callable[..., Any]], Callable[..., Any]]
    """Wraps each view: the host's login and access checks."""
    context: Callable[[HttpRequest], dict[str, Any]]
    """What the frame needs to render (the admin's sidebar, title…)."""
    url_name: Callable[[str], str]
    """The reversible URL name of a console page, e.g. ``"field"``."""
    crumbs: Callable[[list[dict[str, str]]], list[dict[str, str]]] = list
    """The breadcrumbs the frame shows, given the console's own (each
    ``{"label", "url"}``): with the host's own first, where it has some."""
    changelist: Callable[[str, str], str | None] = _no_list
    """The host's list of a model's rows (``"django_sift", "indexjob"``), for
    what the console has no page of its own; None where it has none."""

    def url(self, page: str, *args: Any) -> str:
        return reverse(self.url_name(page), args=args)


def admin_host(site: Any) -> Host:
    """Inside the Django admin: its frame, login and sidebar."""

    def context(request: HttpRequest) -> dict[str, Any]:
        return {
            **site.each_context(request),
            "opts": SearchIndex._meta,
            # Django 6's admin lists breadcrumbs; 5.2's runs them in a div.
            "crumbs_as_list": django.VERSION >= (6, 0),
            # The console brings its own navigation, and needs the width.
            "is_nav_sidebar_enabled": False,
        }

    def changelist(app_label: str, model: str) -> str | None:
        try:
            return reverse(f"{site.name}:{app_label}_{model}_changelist")
        except NoReverseMatch:
            return None

    return Host(
        frame="sift/console/frames/admin.html",
        wrap=site.admin_view,
        context=context,
        url_name=lambda page: f"{site.name}:django_sift_searchindex_{page}",
        changelist=changelist,
    )
